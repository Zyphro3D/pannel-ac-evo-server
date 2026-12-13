"""Gestion du conteneur de jeu ACE EVO — statut, redémarrage, mise à jour SteamCMD."""
import logging
import os
import re
import threading

log = logging.getLogger(__name__)
from datetime import datetime, timezone

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context
from flask_babel import _
from flask_login import login_required

from app.utils import admin_required, superadmin_required

container_mgmt_bp = Blueprint("container_mgmt", __name__)

_ACF_RE   = re.compile(r'"(\w+)"\s+"([^"]*)"')
_APPID    = "4564210"
_updating = threading.Lock()  # empêche les lancements simultanés


def _acf_path() -> str:
    aceserver_dir = os.environ.get("ACESERVER_DIR", "/aceserver")
    return os.path.join(aceserver_dir, "steamapps", f"appmanifest_{_APPID}.acf")


def _parse_acf() -> dict:
    result = {}
    try:
        with open(_acf_path()) as f:
            for m in _ACF_RE.finditer(f.read()):
                result[m.group(1)] = m.group(2)
    except Exception as _e:
        log.debug("ACF parse skipped : %s", _e)
    return result


def _container_name() -> str:
    from app.services.process_manager import _DOCKER_CONTAINER_NAME
    return _DOCKER_CONTAINER_NAME


def _get_container_status() -> dict:
    try:
        from app.services.process_manager import _get_docker_client
        client = _get_docker_client()
        c = client.containers.get(_container_name())
        started = c.attrs["State"].get("StartedAt", "")
        started_dt = None
        if started:
            try:
                started_dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
            except Exception:
                pass
        uptime_s = None
        if started_dt:
            uptime_s = int((datetime.now(timezone.utc) - started_dt).total_seconds())
        return {
            "status":    c.status,
            "started_at": started,
            "uptime_s":  uptime_s,
        }
    except Exception as e:
        return {"status": "unknown", "error": str(e)}


@container_mgmt_bp.route("/api/container/info")
@login_required
@admin_required
def container_info():
    from app.services import steam_updater

    acf       = _parse_acf()
    status    = _get_container_status()
    installed = acf.get("buildid", "?")

    last_check    = steam_updater.load_last_check()
    checked_build = last_check.get("latest_build")
    checked_at    = last_check.get("checked_at")
    checked_at_str = ""
    if checked_at:
        try:
            checked_at_str = datetime.fromtimestamp(checked_at, tz=timezone.utc).strftime("%d/%m/%Y %H:%M")
        except Exception:
            pass

    if not checked_build or installed == "?":
        update_status = "unknown"
    elif checked_build != installed:
        update_status = "update_pending"
    else:
        update_status = "up_to_date"

    return jsonify({
        "container":       status,
        "installed_build": installed,
        "checked_build":   checked_build,
        "update_status":   update_status,
        "last_checked":    checked_at_str,
        "updating":        _updating.locked(),
    })


@container_mgmt_bp.route("/api/container/restart", methods=["POST"])
@login_required
@admin_required
def container_restart():
    """Serveur 1, sur la config de son dernier lancement."""
    try:
        from app.routes.api import _do_start, running_config_name
        from app.services.overview import error_label
        result = _do_start(server_id=1, config_name=running_config_name(1), restart=True)
        if not result["ok"]:
            return jsonify({"ok": False, "error": error_label(result.get("error"))})
        return jsonify({"ok": True})
    except Exception as e:
        log.error("container_restart error: %s", e)
        return jsonify({"ok": False, "error": _("Erreur lors du redémarrage du container")}), 500


def _steam_creds_from_request(data: dict):
    """Valide et normalise les identifiants Steam d'une requête. Retourne
    (steam_user, steam_pass, steam_guard, error_response|None)."""
    steam_user  = (data.get("username") or current_app.config.get("STEAM_USERNAME", "anonymous")).strip() or "anonymous"
    steam_pass  = (data.get("password") or "").strip()
    steam_guard = (data.get("guard_code") or "").strip()

    import re as _re
    if not _re.fullmatch(r'[\w.\-@]{1,64}', steam_user):
        return None, None, None, (jsonify({"error": _("Nom d'utilisateur Steam invalide")}), 400)
    if len(steam_pass) > 128:
        return None, None, None, (jsonify({"error": _("Mot de passe Steam trop long")}), 400)
    if any(ch in steam_pass for ch in ("\n", "\r", "\x00")):
        return None, None, None, (jsonify({"error": _("Mot de passe Steam invalide")}), 400)
    if steam_guard and not _re.fullmatch(r'[A-Za-z0-9]{1,16}', steam_guard):
        return None, None, None, (jsonify({"error": _("Code Steam Guard invalide")}), 400)
    return steam_user, steam_pass, steam_guard, None


@container_mgmt_bp.route("/api/container/check-update", methods=["POST"])
@superadmin_required
def container_check_update():
    """Interroge Steam pour la dernière version publique disponible — ne télécharge rien,
    ne touche pas au serveur de jeu en cours."""
    data = request.get_json(silent=True) or {}
    steamcmd = current_app.config.get("STEAMCMD_PATH", "/opt/steamcmd/steamcmd.sh")
    steam_user, steam_pass, steam_guard, err = _steam_creds_from_request(data)
    if err:
        return err

    if not _updating.acquire(blocking=False):
        return jsonify({"error": _("Une opération SteamCMD est déjà en cours")}), 409

    from app.services import steam_updater

    def _gen():
        try:
            yield from steam_updater.check_update(steamcmd, steam_user, steam_pass, steam_guard, _APPID)
        finally:
            _updating.release()

    return Response(
        stream_with_context(_gen()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@container_mgmt_bp.route("/api/container/update", methods=["POST"])
@superadmin_required
def container_update():
    data          = request.get_json(silent=True) or {}
    steamcmd      = current_app.config.get("STEAMCMD_PATH",  "/opt/steamcmd/steamcmd.sh")
    aceserver_dir = current_app.config.get("ACESERVER_DIR", "/aceserver")
    steam_user, steam_pass, steam_guard, err = _steam_creds_from_request(data)
    if err:
        return err
    appid = _APPID

    # Le verrou n'est acquis qu'après validation complète des entrées, pour ne jamais
    # rester bloqué (locked) si la requête est rejetée avant le début du generator SSE.
    if not _updating.acquire(blocking=False):
        return jsonify({"error": _("Mise à jour déjà en cours")}), 409

    from app.models import Server
    from app.services import steam_updater
    from app.services.process_manager import servers_to_stop

    # Tous les serveurs partagent le même dossier de jeu sur disque (aceserver_dir) — il faut
    # arrêter TOUS ceux en cours d'exécution avant SteamCMD, pas seulement le serveur 1. Désactivés
    # compris : désactiver un serveur le retire des pages, sans l'arrêter.
    all_ids = [srv.id for srv in Server.query.order_by(Server.id).all()]

    messages = steam_updater.detached(
        steam_updater.run_update(
            steamcmd, aceserver_dir, steam_user, steam_pass, steam_guard,
            appid, lambda: servers_to_stop(all_ids),
        ),
        on_end=_updating.release,
    )

    return Response(
        messages,
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── Mise à jour du panel lui-même (manifeste signé, appliquée par l'agent de la machine) ──────

@container_mgmt_bp.route("/api/panel-update/check", methods=["POST"])
@superadmin_required
def panel_update_check():
    from app import _APP_VERSION
    from app.services import panel_update
    result = panel_update.check(_APP_VERSION)
    result["agent"] = panel_update.agent_installed()
    return jsonify(result)


@container_mgmt_bp.route("/api/panel-update/start", methods=["POST"])
@superadmin_required
def panel_update_start():
    from app.services import panel_update
    version = str((request.get_json(silent=True) or {}).get("version", ""))
    known = panel_update.cached()
    # Seule la version annoncée par un manifeste vérifié peut être demandée (l'agent revérifie de son côté)
    if not known.get("available") or known.get("latest") != version:
        return jsonify({"error": _("Vérifiez d'abord les mises à jour")}), 409
    if not panel_update.agent_installed():
        return jsonify({"error": _("Agent de mise à jour absent : relancez une fois la commande d'installation sur la machine")}), 409
    if panel_update.status().get("pending"):
        return jsonify({"error": _("Une mise à jour est déjà demandée")}), 409
    panel_update.request_update(version)
    log.info("Mise à jour du panel demandée vers %s", version)
    return jsonify({"ok": True})


@container_mgmt_bp.route("/api/panel-update/status")
@superadmin_required
def panel_update_status():
    from app import _APP_VERSION
    from app.services import panel_update
    return jsonify({**panel_update.status(), "current": _APP_VERSION})
