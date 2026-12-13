import ipaddress
import json
import logging
import hmac
import hashlib
from pathlib import Path

from flask import Blueprint, jsonify, request, current_app, session
from flask_login import login_required, current_user
from app import limiter

from app.services.server_config import (
    load_config, apply_server_patch, load_cars, load_events,
    list_configs, get_active_config_name, set_active_config,
    create_config, delete_config, check_config, repair_config,
    get_running_server_info, load_config_by_name, rename_config,
    inject_global_server_settings, deploy_config, _current_server_id,
)
from app.services.process_manager import (
    start_server, stop_server, get_status, get_server_logs,
    set_auto_restart, _ensure_race_weekend_file, try_rotation_advance,
    update_session_state, get_player_history, get_container_stats,
    get_server_raw_state, game_update_running,
)
from app.services.rotation_manager import get_rotation, save_rotation
from app.services import config_builder, discord_notifier
from app.services.netutil import came_through_proxy, host_is_internal, ingest_token
from app.models import SessionResult
from app.services.database import db
from app.services.results_parser import parse_result_file, result_type_error, find_same_session, notify_session_summary, scan_and_import, get_parsed
from app.utils import admin_required_json as _admin_required_json

log = logging.getLogger(__name__)

api_bp = Blueprint("api", __name__)


def _verify_ingest_signature(raw_body: bytes) -> bool:
    secret = (current_app.config.get("RESULTS_INGEST_SECRET") or "").encode()
    if secret:
        provided = (
            request.headers.get("X-ACE-Signature")
            or request.headers.get("X-Webhook-Signature")
            or request.headers.get("X-Hub-Signature-256")
            or ""
        ).strip()
        if provided.startswith("sha256="):
            provided = provided.split("=", 1)[1]
        expected = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(provided, expected):
            return True

    # Jeton porté par l'URL construite par le panel (voir server_config._results_post_url) :
    # authentifie le serveur de jeu avec ou sans reverse proxy.
    try:
        sid_q = int(request.args.get("server_id", 1) or 1)
    except (ValueError, TypeError):
        sid_q = 1
    token = request.args.get("sig", "")
    if token and hmac.compare_digest(token, ingest_token(sid_q)):
        return True

    # AssettoCorsaEVOServer.exe (binaire Kunos fermé) poste directement sur
    # ResultsPostUrl sans pouvoir signer la requête — aucun champ pour ça dans
    # sa config. Un secret configuré ne le rendra donc jamais capable de passer
    # la vérif HMAC ci-dessus : sans ce fallback, l'ingestion des résultats est
    # cassée en permanence dès qu'un secret est renseigné. On retombe sur la
    # confiance réseau documentée dans README.md : IP privée = même hôte Docker.
    # Une requête passée par un reverse proxy (Caddy, Cloudflare…) arrive elle aussi d'une IP
    # privée : sans ce test, tout Internet passerait par la confiance réseau.
    remote = request.remote_addr or ""
    if not came_through_proxy() and host_is_internal():
        try:
            if ipaddress.ip_address(remote).is_private:
                return True
        except ValueError:
            pass

    log.warning("Ingest rejeté : signature invalide et origine non fiable (%s, proxy=%s, host=%s)", remote, came_through_proxy(), request.host)
    return False


# ── Serveur ──────────────────────────────────────────────────────────────────

@api_bp.route("/status")
@limiter.limit("120 per minute")
def status():
    sid  = _current_server_id()
    data = get_status(sid)
    if not (current_user.is_authenticated and current_user.is_admin):
        data = {
            "running":    data.get("running"),
            "players":    data.get("players"),
            "started_at": data.get("started_at"),
            "history":    get_player_history(sid)[-30:],
        }
    else:
        if data.get("running"):
            info = get_running_server_info(sid)
            if info:
                if info.get("is_race_weekend"):
                    dur = f"Q:{info['qualifying_dur']} R:{info['race_dur']}"
                else:
                    dur = info["practice_dur"]
                data["nav_label"] = f"{info['circuit']} — {info['mode']} — {dur}"
    return jsonify(data)


@api_bp.route("/server/logs")
@_admin_required_json
def server_logs():
    sid = _current_server_id()
    return jsonify({"logs": get_server_logs(server_id=sid)})


@api_bp.route("/server/container-stats")
@_admin_required_json
def server_container_stats():
    sid   = _current_server_id()
    stats = get_container_stats(sid)
    if stats is None:
        return jsonify({"available": False})
    return jsonify({"available": True, **stats})


def _do_start(auto_restart: bool | None = None, server_id: int = 1, config_name: str | None = None,
              restart: bool = False) -> dict:
    """Démarre le serveur sur ``config_name``, ou sur la config active du serveur de la session.
    ``restart`` : arrête d'abord celui qui tourne. Seule fonction de redémarrage du panel."""
    name   = config_name or get_active_config_name()
    config = load_config_by_name(name) if config_name else load_config()
    if config is None:
        return {"ok": False, "error": "config_not_found"}
    result, server = _launch(name, config, server_id, auto_restart, restart)
    if result.get("ok"):
        discord_notifier.safe_notify(discord_notifier.notify_start, config, name,
                                     server_id=server_id, server_name=server.name or "")
    return result


def _launch(name: str, config: dict, server_id: int, auto_restart: bool | None, restart: bool):
    """Prépare tout AVANT d'arrêter le serveur en marche : une config illisible ou refusée ne doit pas
    le laisser éteint. Rend (résultat, serveur)."""
    if auto_restart is None:
        auto_restart = _default_auto_restart(server_id)
    if game_update_running():       # l'arrêter ici l'empêcherait de repartir à la fin de la mise à jour
        return {"ok": False, "error": "game_update_running"}, None

    if config["Event"].get("SelectedSessionTypeValue") == "GameModeType_RACE_WEEKEND":
        try:
            exe = Path(current_app.config["ACESERVER_EXE_PATH"])
            _ensure_race_weekend_file(exe)
        except Exception as e:
            log.warning("_ensure_race_weekend_file failed: %s", e)

    inject_global_server_settings(config)

    # Ports et nom propres au serveur (multi-serveur : chaque serveur a son port externe)
    from app.models import Server as _Server
    server = db.session.get(_Server, server_id)
    if server is None:
        return {"ok": False, "error": "Serveur introuvable"}, None

    # Déploie la config dans server-{id}/ avec les bons ports (tracking + rotation)
    deploy_config(name, server_id)

    serverconfig_b64, seasondefinition_b64 = config_builder.build_launch_args(
        config, tcp_listener=server.tcp_port, udp_listener=server.udp_port, server_name=server.name,
        server_id=server_id)

    st = get_status(server_id)
    if restart or (st["running"] and st["config"] != name):
        stopped = stop_server(server_id)
        if not stopped.get("ok") and stopped.get("error") != "process_not_found":   # rien à arrêter : on démarre
            return stopped, server
    return start_server(serverconfig_b64, seasondefinition_b64, name, auto_restart=auto_restart,
                        server_id=server_id, http_port=server.http_port), server


def running_config_name(server_id: int) -> str:
    """Config du dernier lancement ; la config active si son fichier n'existe plus."""
    name = get_server_raw_state(server_id).get("config")
    return name if name in list_configs() else get_active_config_name(server_id)


def _action_json(result: dict):
    if not result.get("ok"):
        from app.services import overview
        result = {**result, "detail": overview.error_label(result.get("error"))}
    return jsonify(result)


def _default_auto_restart(server_id: int) -> bool:
    """Garde le réglage du serveur s'il tourne déjà ; activé sinon (avant : désactivé
    à chaque lancement ou changement de config, donc oublié en prod)."""
    state = get_server_raw_state(server_id) or {}
    return bool(state.get("auto_restart", True))


@api_bp.route("/server/start", methods=["POST"])
@login_required
@_admin_required_json
def server_start():
    try:
        data = request.get_json(silent=True) or {}
        result = _do_start(auto_restart=(bool(data["auto_restart"]) if "auto_restart" in data else None),
                           server_id=_current_server_id())
    except Exception as e:
        log.exception("Server action failed")
        result = {"ok": False, "error": str(e)}
    return _action_json(result)


@api_bp.route("/server/auto-restart", methods=["POST"])
@login_required
@_admin_required_json
def server_auto_restart():
    data = request.get_json(force=True) or {}
    enabled = bool(data.get("enabled", False))
    return jsonify(set_auto_restart(enabled, server_id=_current_server_id()))


@api_bp.route("/server/stop", methods=["POST"])
@login_required
@_admin_required_json
def server_stop():
    return _action_json(_do_stop(_current_server_id()))


def _do_stop(sid: int) -> dict:
    config_name = get_status(sid).get("config") or get_active_config_name(sid)
    from app.models import Server as _Server
    _stop_srv = db.session.get(_Server, sid)
    result = stop_server(sid)
    if result.get("ok"):
        discord_notifier.safe_notify(discord_notifier.notify_stop, config_name,
                                     server_id=sid, server_name=_stop_srv.name if _stop_srv else "")
    return result


@api_bp.route("/server/restart", methods=["POST"])
@login_required
@_admin_required_json
def server_restart():
    sid = _current_server_id()
    prev_auto_restart = get_status(sid).get("auto_restart", False)
    try:
        result = _do_start(auto_restart=prev_auto_restart, server_id=sid, restart=True)
    except Exception as e:
        log.exception("Server action failed")
        result = {"ok": False, "error": str(e)}
    return _action_json(result)


@api_bp.route("/servers/<int:server_id>/<any(start, stop, restart):action>", methods=["POST"])
@login_required
@_admin_required_json
def servers_action(server_id, action):
    """Vue d'ensemble : agit sur un serveur précis, sans changer celui choisi dans la session.
    Le redémarrage garde la configuration en cours (la config active peut être une autre, ouverte
    pour modification ou remplacée par le roulement), sauf si ``use_active`` demande la config active."""
    from app.models import Server as _Server
    from app.services import overview
    srv = db.session.get(_Server, server_id)
    if srv is None or not srv.is_enabled:
        return jsonify({"ok": False, "error": "not_found"}), 404
    try:
        if action == "stop":
            result = _do_stop(server_id)
        else:
            use_active = bool((request.get_json(silent=True) or {}).get("use_active"))
            name = get_active_config_name(server_id) if use_active else running_config_name(server_id)
            if not name:
                result = {"ok": False, "error": "config_not_found"}
            else:
                result = _do_start(server_id=server_id, config_name=name, restart=(action == "restart"))
    except Exception as e:
        log.exception("Server action failed")
        result = {"ok": False, "error": str(e)}
    overview.note_action(server_id, result)
    return _action_json(result)


# ── Config active ─────────────────────────────────────────────────────────────

@api_bp.route("/config", methods=["GET"])
@login_required
@_admin_required_json
def get_config():
    return jsonify(load_config())


@api_bp.route("/config", methods=["POST"])
@login_required
@_admin_required_json
def post_config():
    patch = request.get_json(force=True) or {}
    updated = apply_server_patch(patch, is_superadmin=current_user.is_superadmin)
    return jsonify({"ok": True, "config": updated})


# ── Gestion des fichiers de config ───────────────────────────────────────────

@api_bp.route("/configs", methods=["GET"])
@login_required
@_admin_required_json
def get_configs():
    return jsonify({
        "configs": list_configs(),
        "active": get_active_config_name(),
    })


@api_bp.route("/configs/select", methods=["POST"])
@login_required
@_admin_required_json
def select_config():
    name = (request.get_json(force=True) or {}).get("name", "")
    if set_active_config(name):
        return jsonify({"ok": True, "active": name})
    return jsonify({"ok": False, "error": "not_found"}), 404


@api_bp.route("/configs/create", methods=["POST"])
@login_required
@_admin_required_json
def create_config_route():
    data = request.get_json(force=True) or {}
    name = data.get("name", "").strip()
    copy_from = data.get("copy_from")
    if not name:
        return jsonify({"ok": False, "error": "name_required"}), 400
    return jsonify(create_config(name, copy_from))


@api_bp.route("/configs/<name>", methods=["GET"])
@login_required
@_admin_required_json
def get_config_by_name(name):
    if name not in list_configs():
        return jsonify({"ok": False, "error": "not_found"}), 404
    data = load_config_by_name(name)
    if data is None:
        return jsonify({"ok": False, "error": "read_error"}), 500
    return jsonify(data)


@api_bp.route("/configs/delete", methods=["POST"])
@login_required
@_admin_required_json
def delete_config_route():
    name = (request.get_json(force=True) or {}).get("name", "")
    return jsonify(delete_config(name))


@api_bp.route("/configs/rename", methods=["POST"])
@login_required
@_admin_required_json
def rename_config_route():
    data = request.get_json(force=True) or {}
    old_name = data.get("old_name", "")
    new_name = data.get("new_name", "").strip()
    if not new_name:
        return jsonify({"ok": False, "error": "name_required"}), 400
    return jsonify(rename_config(old_name, new_name))


# ── Réparation de config ─────────────────────────────────────────────────────

@api_bp.route("/config/check", methods=["GET"])
@login_required
@_admin_required_json
def config_check():
    issues = check_config()
    return jsonify({"ok": len(issues) == 0, "issues": issues})


@api_bp.route("/config/repair", methods=["POST"])
@login_required
@_admin_required_json
def config_repair():
    return jsonify(repair_config())


# ── Données de référence ─────────────────────────────────────────────────────

@api_bp.route("/cars")
@login_required
@_admin_required_json
def get_cars():
    return jsonify(load_cars())


@api_bp.route("/events/<mode>")
@login_required
@_admin_required_json
def get_events(mode):
    if mode not in ("practice", "race"):
        return jsonify({"ok": False, "error": "invalid mode"}), 400
    return jsonify(load_events(mode))


# ── Résultats de session ──────────────────────────────────────────────────────

@api_bp.route("/results/ingest", methods=["POST"])
@limiter.limit("60 per hour")
def results_ingest():
    """Reçoit la notification de fin de session d'AssettoCorsaEVOServer."""
    # Vérifie la signature HMAC AVANT tout traitement : une requête non signée ne
    # doit déclencher aucune lecture d'état (fichier disque, appel Docker is_running,
    # requête HTTP de comptage joueurs). Refuser d'abord, agir ensuite.
    request.max_content_length = 16 * 1024 * 1024   # un résultat réel pèse moins de 300 Ko ; avant authentification
    raw_body = request.get_data(cache=True) or b""
    if not _verify_ingest_signature(raw_body):
        return jsonify({"ok": False, "error": "invalid_signature"}), 403

    # server_id identifie quel serveur envoie ce webhook (serveur N configure
    # ResultsPostUrl avec ?server_id=N). Défaut 1 pour rétrocompat.
    try:
        sid = int(request.args.get("server_id", 1) or 1)
    except (ValueError, TypeError):
        sid = 1

    # ACE EVO peut envoyer le webhook après avoir arrêté le serveur — is_running()
    # serait False et get_status() retournerait config=None. On lit l'état brut
    # directement pour conserver config_name et run_id même si le container vient
    # de s'arrêter.
    _raw_state = get_server_raw_state(sid)
    _st = get_status(sid)
    current_config = _st.get("config") or _raw_state.get("config") or None
    current_run_id = _st.get("run_id")  or _raw_state.get("run_id")  or None

    imported = 0
    just_ended = False      # la séance vient de finir : roulement et état de séance à mettre à jour
    data = request.get_json(silent=True)
    final_session_type = ""

    if data:
        bad_field = result_type_error(data)
        if bad_field:
            log.warning("Ingest rejeté : champ %s au mauvais type (server=%d)", bad_field, sid)
            return jsonify({"ok": False, "error": "invalid_result", "field": bad_field}), 400
        raw_str  = json.dumps(data)
        raw_hash = hashlib.sha256(raw_str.encode()).hexdigest()
        parsed   = parse_result_file(data)
        known = (SessionResult.query.filter_by(raw_json_hash=raw_hash).first()
                 or find_same_session(data, parsed, sid))     # déjà importé depuis le fichier results/
        if known:
            # Fichier lu juste avant cet envoi, pour le lancement en cours : le roulement n'est pas encore
            # parti. Après le roulement, run_id a changé : un envoi répété ne le déclenche pas deux fois.
            just_ended = known.source == "file" and bool(current_run_id) and known.run_id == current_run_id
            log.info("Résultats webhook en double ignorés (hash=%s…)", raw_hash[:8])
        else:
            result = SessionResult(
                raw_json=raw_str,
                raw_json_hash=raw_hash,
                source="webhook",
                track=parsed["track"][:200],
                session_type=parsed["session_type"][:60],
                config_name=current_config,
                run_id=current_run_id,
                server_id=sid,
            )
            db.session.add(result)
            db.session.commit()
            log.info("Résultats reçus via webhook : track=%r type=%r config=%r run=%r id=%d",
                     parsed["track"], parsed["session_type"], current_config, current_run_id, result.id)
            imported = 1
            try:
                from app.routes.leaderboard import invalidate_circuits_cache
                invalidate_circuits_cache()
            except Exception:
                pass
            notify_session_summary(parsed, sid)
        final_session_type = parsed["session_type"]
    else:
        log.info("results/ingest: body vide, scan du dossier aceserver (run=%r)", current_run_id)
        aceserver_dir = current_app.config.get("ACESERVER_DIR", "/aceserver")
        if sid:     # dossier propre au serveur s'il existe : pas de fichier d'un autre serveur rattaché à celui-ci
            from pathlib import Path as _Path
            propre = _Path(aceserver_dir) / "results" / f"server-{sid}"
            if propre.is_dir():
                aceserver_dir = str(propre)
        imported = scan_and_import(aceserver_dir, config_name=current_config,
                                   run_id=current_run_id, server_id=sid)
        if not imported:
            log.warning("results/ingest: aucun nouveau fichier trouvé après scan")
        else:
            last_r = (SessionResult.query
                      .filter_by(run_id=current_run_id)
                      .order_by(SessionResult.received_at.desc())
                      .first())
            if last_r:
                final_session_type = last_r.session_type or ""

    just_ended = just_ended or bool(imported)
    if just_ended and current_config:
        try_rotation_advance(final_session_type, current_config, server_id=sid)

    if just_ended and final_session_type:
        try:
            update_session_state(final_session_type, server_id=sid)
        except Exception as e:
            log.warning("update_session_state failed: %s", e)

    return jsonify({"ok": True, "imported": imported})


_PILOT_OPAQUE_KEYS = ("guid", "driver_key", "car_key", "car_id")


def _strip_pii_for_pilot(parsed: dict, raw: dict | None = None) -> dict:
    """Retire les identifiants de joueur pour les pilotes non-admin, comme _TIMING_STRIP_FIELDS
    dans live.py : le SteamID (player_id) et le guid du jeu, identifiant stable d'un joueur d'une
    session à l'autre, présent aussi dans les tours, incidents et pénalités. Sans ça, tout pilote
    connecté peut scripter /api/results/<id> sur toute la plage d'ID et reconstituer la table
    identifiant → pseudo de la communauté. Les guid deviennent des étiquettes propres à la réponse
    (« j1 », « j2 »…) : les liens entre tours, pilotes et incidents restent lisibles.
    Retourne une copie : `parsed` vient du cache partagé de get_parsed, le modifier en place
    effacerait les SteamID pour les exports admin, les championnats et l'ELO. `raw` (relu à
    chaque requête) est modifié en place."""
    labels: dict[str, str] = {}

    def opaque(value):
        key = json.dumps(value, sort_keys=True, default=str)
        return labels.setdefault(key, f"j{len(labels) + 1}")

    def clean(node):
        if isinstance(node, dict) and node and set(node) <= {"a", "b"}:   # guid nu (driver_standings…)
            return opaque(node)
        if isinstance(node, dict):
            return {k: (opaque(v) if k in _PILOT_OPAQUE_KEYS else clean(v))
                    for k, v in node.items() if k != "player_id"}
        if isinstance(node, (list, tuple)):
            return [clean(v) for v in node]
        return node

    parsed = clean(parsed)
    if raw is not None:
        cleaned = clean(raw)
        raw.clear()
        raw.update(cleaned)
    return parsed


@api_bp.route("/results")
@login_required
def get_results():
    """Retourne les 50 dernières sessions avec classement parsé."""
    rows = (SessionResult.query
            .order_by(SessionResult.received_at.desc())
            .limit(50).all())
    out = []
    for r in rows:
        try:
            parsed = get_parsed(r)
        except Exception as e:
            log.warning("Failed to parse result id=%s: %s", r.id, e)
            parsed = {}
        if not current_user.is_admin:
            parsed = _strip_pii_for_pilot(parsed)
        out.append({
            "id":           r.id,
            "received_at":  r.received_at.isoformat(),
            "source":       r.source,
            "track":        r.track,
            "session_type": r.session_type,
            "parsed":       parsed,
        })
    return jsonify(out)


# ── Rotation de configs ───────────────────────────────────────────────────────

@api_bp.route("/rotation/start", methods=["POST"])
@login_required
@_admin_required_json
def rotation_start():
    """Démarre le serveur sur le premier fichier du roulement."""
    sid = _current_server_id()
    rot = get_rotation(sid)
    if not rot.get("enabled") or not rot.get("configs"):
        return jsonify({"ok": False, "error": "rotation_disabled_or_empty"}), 400

    first_cfg = rot["configs"][0]
    cfg_data  = load_config_by_name(first_cfg)
    if cfg_data is None:
        return jsonify({"ok": False, "error": "config_not_found", "name": first_cfg}), 404

    cfg_data.setdefault("Server", {})["IsCycleEnabled"] = False

    # Déploie toutes les configs du cycle dans server-{id}/ avec les bons ports
    for _cfg_name in rot["configs"]:
        deploy_config(_cfg_name, sid)

    try:
        result, srv = _launch(first_cfg, cfg_data, sid, None, restart=get_status(sid)["running"])
    except Exception as e:
        log.exception("Server action failed")
        result, srv = {"ok": False, "error": str(e)}, None

    if result.get("ok"):
        discord_notifier.safe_notify(
            discord_notifier.notify_rotation_start, rot["configs"], bool(rot.get("cycle")),
            server_id=sid, server_name=srv.name or "",
        )

    return _action_json(result)


@api_bp.route("/rotation", methods=["GET"])
@login_required
@_admin_required_json
def get_rotation_route():
    return jsonify(get_rotation(_current_server_id()))


@api_bp.route("/rotation", methods=["POST"])
@login_required
@_admin_required_json
def post_rotation_route():
    data = request.get_json(force=True) or {}
    save_rotation(data, _current_server_id())
    return jsonify({"ok": True})


@api_bp.route("/results/<int:result_id>")
@login_required
def get_result(result_id):
    """Retourne le détail complet d'une session."""
    r = db.get_or_404(SessionResult, result_id)
    parsed = get_parsed(r)
    raw = json.loads(r.raw_json)
    if not current_user.is_admin:
        parsed = _strip_pii_for_pilot(parsed, raw)
    return jsonify({
        "id":           r.id,
        "received_at":  r.received_at.isoformat(),
        "source":       r.source,
        "parsed":       parsed,
        "raw":          raw,
    })


# ── Client TCP — chat in-game ─────────────────────────────────────────────────

@api_bp.route("/live/chat", methods=["POST"])
@_admin_required_json
def live_chat():
    data = request.get_json(force=True) or {}
    text = (data.get("message") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "empty"}), 400
    if len(text) > 200:
        return jsonify({"ok": False, "error": "too_long"}), 400
    try:
        from app.services import ace_tcp_client, audit
        sid  = max(1, int(request.args.get("server") or session.get("current_server_id") or 1))
        parts = text[1:].split() if text.startswith("\\") else []
        cmd = parts[0].lower() if parts else ""
        if cmd and cmd != "admin":
            # Commande admin saisie sur la page Live : le bot est ré-élevé juste avant (le battement
            # de connexion efface son statut admin), puis ban/Discord comme pour /live/admin_cmd.
            sent, err = ace_tcp_client.send_admin_command(text, sid)
            num, extra = parts[1] if len(parts) > 1 else "", " ".join(parts[2:])
            _audit_command(cmd, num, extra, sid, sent)
            if sent:
                _after_admin_command(cmd, num, extra, sid)
            return jsonify({"ok": sent, "error": None if sent else (err or "not_connected")})
        sent = ace_tcp_client.send_chat(text, sid)
        # Jamais le texte : « \admin <mot de passe> » passe aussi par ici.
        audit.record("live.admin_login" if cmd else "live.chat", detail={"server": sid}, ok=sent)
        return jsonify({"ok": sent, "error": None if sent else "not_connected"})
    except Exception as e:
        log.warning("live_chat error: %s", e)
        return jsonify({"ok": False, "error": str(e)}), 500


@api_bp.route("/live/tcp_status")
@_admin_required_json
def live_tcp_status():
    try:
        from app.services import ace_tcp_client
        sid = max(1, int(request.args.get("server") or session.get("current_server_id") or 1))
        return jsonify({
            "connected":   ace_tcp_client.is_connected(sid),
            "leaderboard": ace_tcp_client.get_leaderboard(sid),
        })
    except Exception as e:
        return jsonify({"connected": False, "leaderboard": [], "error": str(e)})


_LIVE_COMMANDS = {"kick", "ban", "to_pit", "mute", "unmute", "add_time",
                  "add_penalty", "del_penalty", "ballast", "restrictor", "skip"}


def _audit_command(cmd: str, car_num: str, extra: str, sid: int, sent: bool) -> None:
    """Commande en direct dans le journal d'audit : laquelle, sur quel pilote, par qui. Une commande
    tapée à la main que l'on ne connaît pas est notée sans son texte : il peut contenir un mot de passe."""
    from app.services import ace_tcp_client, audit
    if cmd not in _LIVE_COMMANDS:
        audit.record("live.command", target="?", detail={"server": sid}, ok=sent)
        return
    name = (ace_tcp_client.get_driver_by_num(car_num, sid) or {}).get("name", "") if car_num else ""
    detail = {"server": sid}
    if extra:
        detail["extra"] = extra[:100]
    audit.record(f"live.{cmd}", target=f"#{car_num} {name}".strip() if car_num else "", detail=detail, ok=sent)


def _after_admin_command(cmd: str, car_num: str, extra: str, sid: int) -> bool:
    """Suites d'une commande admin envoyée : enregistre un bannissement dans la page Accès et
    prévient Discord. Retourne True si une règle de bannissement a été écrite."""
    from app.services import ace_tcp_client
    recorded = False
    driver = ace_tcp_client.get_driver_by_num(car_num, sid) if car_num else {}
    if cmd == "ban" and car_num:
        try:
            recorded = _record_ban(driver)
        except Exception as _e:
            log.warning("bannissement non enregistré dans la page Accès : %s", _e)
    try:
        from app.services import discord_notifier
        from app.models import Server as _Server
        if cmd not in discord_notifier._CMD_LABELS:
            return recorded          # commande inconnue ou sans libellé : pas de message Discord
        srv = db.session.get(_Server, sid)
        discord_notifier.safe_notify(
            discord_notifier.notify_admin_action, cmd, driver.get("name", "?"), car_num, extra,
            current_user.username, server_id=sid, server_name=srv.name if srv else "",
        )
    except Exception as _e:
        log.debug("Discord admin_action notification skipped : %s", _e)
    return recorded


def _record_ban(driver: dict) -> bool:
    """Enregistre dans la page Accès le joueur banni en direct (\\ban), pour que le bannissement
    survive aux redémarrages quand le contrôle d'accès est activé. True si une règle a été écrite."""
    from app.models import AccessRule
    from app.services import access_control
    steam_id = (driver or {}).get("steam_id", "")
    if not access_control.valid_steam_id(steam_id):
        return False
    rule = AccessRule.query.filter_by(steam_id=steam_id).first()
    if rule is None:
        rule = AccessRule(steam_id=steam_id)
        db.session.add(rule)
    rule.banned = True
    rule.label = rule.label or (driver.get("name") or "")[:100]
    db.session.commit()
    return True


@api_bp.route("/live/admin_cmd", methods=["POST"])
@_admin_required_json
def live_admin_cmd():
    """Envoie une commande admin in-game via le chat TCP."""
    data    = request.get_json(force=True) or {}
    cmd     = (data.get("cmd") or "").strip().lower()
    car_num = str(data.get("car_num", "")).strip()
    extra   = str(data.get("extra", "")).strip()

    if cmd not in _LIVE_COMMANDS:
        return jsonify({"ok": False, "error": "invalid_cmd"}), 400

    if cmd == "skip":
        msg = "\\skip"
    elif car_num:
        msg = f"\\{cmd} {car_num}" + (f" {extra}" if extra else "")
    else:
        return jsonify({"ok": False, "error": "car_num_required"}), 400

    try:
        from app.services import ace_tcp_client
        _cmd_sid = _current_server_id()
        sent, _err = ace_tcp_client.send_admin_command(msg, _cmd_sid)
        log.info("admin_cmd: %r → sent=%s", msg, sent)
        _audit_command(cmd, car_num, extra, _cmd_sid, sent)
        recorded = _after_admin_command(cmd, car_num, extra, _cmd_sid) if sent else False
        return jsonify({"ok": sent, "cmd": msg, "ban_recorded": recorded,
                        "error": None if sent else "not_connected"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@api_bp.route("/live/tcp_debug")
@_admin_required_json
def live_tcp_debug():
    """Endpoint de diagnostic : retourne les données brutes reçues via TCP."""
    try:
        from app.services import ace_tcp_client
        from app.services.live_state import build_state_cached
        sid       = _current_server_id()
        state     = build_state_cached(sid)
        tcp_lb    = ace_tcp_client.get_leaderboard(sid)
        log_sids  = [d.get('steam_id') for d in state.get('drivers', [])]
        tcp_sids  = [e.get('steam_id') for e in tcp_lb]
        return jsonify({
            "tcp_connected":  ace_tcp_client.is_connected(sid),
            "log_steam_ids":  log_sids,
            "tcp_steam_ids":  tcp_sids,
            "tcp_leaderboard": tcp_lb,
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})
