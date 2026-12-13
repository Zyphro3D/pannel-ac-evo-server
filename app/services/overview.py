"""Vue d'ensemble : joueurs, état et erreurs de tous les serveurs de jeu sur une seule page.

Un conteneur « en marche » ne suffit pas à dire qu'un serveur va bien : on vérifie aussi que le jeu
répond, qu'il ne plante pas en boucle et qu'il est déclaré chez Kunos (sans ça, il est absent de la
liste des serveurs dans le jeu)."""
import logging
import re
import time
from datetime import timedelta

from flask_babel import gettext as _

log = logging.getLogger(__name__)

STARTING_S = 120         # délai laissé au jeu pour répondre après un démarrage
RELAUNCH_S = 30          # délai laissé au watchdog pour relancer un serveur tombé
LOOP_WINDOW_S = 600      # plantages rapprochés : LOOP_COUNT dans cette fenêtre = plantage en boucle
LOOP_COUNT = 3
_LOG_LINES = 1000        # environ 40 min de journal ; le jeu contacte Kunos toutes les 2 min
_LOG_TTL = 60.0

_RE_ERROR = re.compile(r"\[(?:error|critical|fatal)\]|unhandled exception", re.I)
# Erreurs que le jeu écrit en fonctionnement normal (relevé sur 10 serveurs en 0.9). Les coupures avec
# Kunos (VSERVER) ont leur propre indicateur.
_RE_NOISE = re.compile(r"doesn't implement message handler|Couldn't create lap from opensplits"
                       r"|(?:RECV|SEND) error detected|tcp_socket\.send|track_limits_left|VSERVER", re.I)
_RE_BACKEND_OK = re.compile(r"Outbound msg to backend: .*\(Success: true\)")
_RE_BACKEND_KO = re.compile(r"VSERVER (?:Error|Disconnected)|Outbound msg to backend: .*\(Success: false\)")

_samples_cache: tuple[float, dict] = (float("-inf"), {})
_log_cache: dict[int, tuple[float, dict]] = {}
_action_errors: dict[int, str] = {}     # dernier démarrage refusé, par serveur (affiché tant qu'il est arrêté)


def note_action(server_id: int, result: dict) -> None:
    """Retient l'échec d'une action, ou l'efface si elle a réussi ; le journal est relu aussitôt."""
    _log_cache.pop(server_id, None)
    if result.get("ok"):
        _action_errors.pop(server_id, None)
    else:
        _action_errors[server_id] = error_label(result.get("error"))


def error_label(code) -> str:
    return {
        "server_already_running":        _("Le serveur tourne déjà."),
        "aceserver_container_not_found": _("Conteneur introuvable."),
        "config_not_found":              _("Configuration introuvable ou illisible."),
        "launch_failed":                 _("Le serveur de jeu n'a pas pu être lancé."),
        "docker_stop_failed":            _("Docker a refusé l'arrêt : le serveur tourne toujours."),
        "game_update_running":           _("Mise à jour du jeu en cours : réessayez quand elle est finie."),
        "process_not_found":             _("Le serveur ne tournait pas."),
    }.get(code, str(code or _("Erreur")))


def scan_log(text: str) -> dict:
    """``listed`` : déclaré chez Kunos (None = le journal n'en dit rien) ; ``errors`` : 3 dernières
    erreurs inhabituelles ; ``tail`` : 3 dernières lignes, pour un arrêt sans erreur écrite."""
    listed, errors, lines = None, [], [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in lines:
        if _RE_BACKEND_OK.search(ln):
            listed = True
        elif _RE_BACKEND_KO.search(ln):
            listed = False
        if _RE_ERROR.search(ln) and not _RE_NOISE.search(ln) and ln not in errors:
            errors.append(ln)
    return {"listed": listed, "errors": [e[:300] for e in errors[-3:]], "tail": [ln[:300] for ln in lines[-3:]]}


def _log_facts(server_id: int) -> dict:
    from app.services.process_manager import get_server_logs
    cached = _log_cache.get(server_id)
    if cached and time.monotonic() - cached[0] < _LOG_TTL:
        return cached[1]
    facts = scan_log(get_server_logs(_LOG_LINES, server_id))
    _log_cache[server_id] = (time.monotonic(), facts)
    return facts


def _container_facts(srv) -> dict:
    """État réel du serveur, sans le cache de is_running() : il doit être juste dès la fin d'une action."""
    from app.services import process_manager as pm
    facts = {"docker": True, "exists": True, "running": False, "uptime_s": None, "down_s": None,
             "exit_code": None, "oom": False}
    if pm._DEPLOY_MODE != "docker_split":
        facts["running"] = pm.is_running(srv.id)
        started = pm.get_server_raw_state(srv.id).get("started_at")
        if facts["running"] and started:
            facts["uptime_s"] = max(0, int(time.time() - started))
        return facts
    import docker
    try:
        c = pm._get_docker_client().containers.get(pm._DOCKER_CONTAINER_NAME if srv.id == 1 else srv.container_name)
    except docker.errors.NotFound:
        return {**facts, "exists": False}
    except Exception as e:
        pm._reset_docker_client()
        log.warning("vue d'ensemble : Docker injoignable : %s", e)
        return {**facts, "docker": False}
    st = c.attrs.get("State", {})
    facts["running"] = c.status == "running"
    started, finished = pm._docker_time(st.get("StartedAt", "")), pm._docker_time(st.get("FinishedAt", ""))
    if facts["running"]:
        facts["uptime_s"] = max(0, int(time.time() - started)) if started else None
    else:
        facts["down_s"] = max(0, int(time.time() - finished)) if finished else None
        facts["exit_code"], facts["oom"] = st.get("ExitCode"), bool(st.get("OOMKilled"))
    return facts


def classify(facts: dict, wanted: bool, auto_restart: bool, responds: bool, crashes_recent: int,
             listed: bool | None, looping: bool = False) -> tuple[str, str]:
    """(état, explication). États : ok, warning, starting, stopped, error.
    ``wanted`` : le serveur doit tourner (un arrêt volontaire efface son fichier d'état)."""
    if not facts["docker"]:
        return "error", _("Docker ne répond pas : état du serveur inconnu.")
    if not facts["exists"]:
        return "error", _("Conteneur introuvable.")
    if looping and wanted:
        return "error", _("Plante en boucle : nouvel essai toutes les 5 minutes.")
    if crashes_recent >= LOOP_COUNT and wanted:
        return "error", _("Plante en boucle : %(n)s plantages en 10 minutes.", n=crashes_recent)
    if facts["running"] and wanted:
        if responds:
            if listed is False:
                return "warning", _("Coupé de Kunos : absent de la liste des serveurs dans le jeu.")
            return "ok", ""
        if facts["uptime_s"] is not None and facts["uptime_s"] < STARTING_S:
            return "starting", _("Le jeu charge.")
        return "error", _("En marche, mais le jeu ne répond pas.")
    if not wanted:
        return "stopped", ""
    if auto_restart and facts["down_s"] is not None and facts["down_s"] < RELAUNCH_S:
        return "starting", _("Relance automatique en cours.")
    if facts["oom"]:
        return "error", _("Arrêté par manque de mémoire.")
    if facts["exit_code"] is not None:
        return "error", _("S'est arrêté tout seul (code %(code)s).", code=facts["exit_code"])
    return "error", _("S'est arrêté tout seul.")


def _samples_24h() -> dict[int, dict]:
    """Par serveur : pic de joueurs et pic de chaque heure, disponibilité, CPU / mémoire de la dernière
    mesure (une par minute). La clé 0 porte le pic horaire de tous les serveurs réunis."""
    from sqlalchemy import Integer, cast, func
    from app.models import HealthSample, _utcnow
    from app.services.database import db
    H, now = HealthSample, _utcnow()
    since = now - timedelta(hours=24)
    # tranche 0 = il y a 24 h, 23 = l'heure qui vient de s'écouler
    slot = cast((func.julianday(H.ts) - func.julianday(since)) * 24, Integer)
    out = {0: {"hours": [0] * 24}}
    for sid, h, peak, up, n in (db.session.query(H.server_id, slot, func.max(H.players), func.sum(cast(H.running, Integer)),
                                                 func.count(H.id)).filter(H.ts >= since).group_by(H.server_id, slot)):
        d = out.setdefault(sid, {"hours": [0] * 24, "up": 0, "n": 0, "cpu": None, "mem_mb": None})
        h = min(max(h, 0), 23)
        d["hours"][h] = max(d["hours"][h], peak or 0)
        d["up"] += up or 0
        d["n"] += n
    for sid, d in out.items():
        d["peak"] = max(d["hours"])
        if sid:
            d["availability"] = round(d.pop("up") / d.pop("n") * 100, 1)
    minute = func.strftime("%Y-%m-%d %H:%M", H.ts)
    for h, total in db.session.query(func.min(slot), func.sum(H.players)).filter(H.ts >= since).group_by(minute):
        h = min(max(h, 0), 23)
        out[0]["hours"][h] = max(out[0]["hours"][h], total or 0)
    out[0]["peak"] = max(out[0]["hours"])
    for r in H.query.filter(H.ts >= now - timedelta(minutes=3), H.running.is_(True)).order_by(H.ts):
        out[r.server_id].update(cpu=round(r.cpu), mem_mb=round(r.mem_mb))
    return out


def _samples_cached() -> dict[int, dict]:
    global _samples_cache
    if time.monotonic() - _samples_cache[0] > _LOG_TTL:
        _samples_cache = (time.monotonic(), _samples_24h())
    return _samples_cache[1]


def _track(config_name: str) -> dict:
    """Circuit d'une configuration, avec sa photo (media/circuits) et son tracé s'ils existent."""
    from pathlib import Path
    from app.services.server_config import load_config_by_name
    from app.services.track_map import get_track_svg_name
    cfg = load_config_by_name(config_name) if config_name else None
    parts = ((cfg or {}).get("Event", {}).get("SelectedTrackValue") or "").split("|")
    name, layout = parts[0], parts[1] if len(parts) > 1 else ""
    media = Path(__file__).parents[2] / "media"
    slug = lambda s: re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")  # noqa: E731
    # photo du tracé, sinon celle du circuit
    photos = [f"circuits/{slug(name)}_{slug(layout)}.webp", f"circuits/{slug(name)}.webp"] if name else []
    return {"name": name, "layout": layout, "photo": next((p for p in photos if (media / p).exists()), ""), "svg": get_track_svg_name(name, layout)}


def short_names(names: list[str]) -> list[str]:
    """Retire le préfixe « Marque | » partagé par au moins la moitié des serveurs (deux au minimum)."""
    heads = [n.split(" | ", 1)[0] if " | " in n else None for n in names]
    return [n.split(" | ", 1)[1] if h and heads.count(h) >= max(2, len(names) / 2) else n for n, h in zip(names, heads)]


def _machine(app_config) -> dict:
    import psutil
    from app.services.health import _disk
    mem = psutil.virtual_memory()
    return {"cpu": round(psutil.cpu_percent(interval=None)), "mem_pct": round(mem.percent),
            "mem_free_gb": round(mem.available / 1e9, 1), "disk": _disk(app_config.get("ACESERVER_DIR", "/"))}


def _server_row(srv, samples: dict) -> dict:
    from app.services import ace_tcp_client, process_manager as pm
    from app.services.rotation_manager import get_next_config
    from app.services.server_config import get_active_config_name, get_running_server_info
    facts, state = _container_facts(srv), pm.get_server_raw_state(srv.id)
    config = state.get("config") or get_active_config_name(srv.id)
    up = facts["running"] and bool(state)
    players = pm.get_player_count(srv.id) if up else None
    logs = _log_facts(srv.id) if state and facts["docker"] and facts["exists"] else scan_log("")
    crashes = pm.get_crash_times(srv.id)
    now = time.time()
    # plantages d'avant ce lancement : déjà réglés par un redémarrage demandé
    since = max(now - LOOP_WINDOW_S, state.get("run_started_at") or 0)
    status, reason = classify(facts, bool(state), state.get("auto_restart", False), players is not None,
                              sum(1 for t in crashes if t > since), logs["listed"],
                              looping=pm.in_crash_loop(srv.id))
    errors = logs["errors"] or (logs["tail"] if status == "error" else [])
    if status == "stopped" and srv.id in _action_errors:
        status, reason = "error", _("Démarrage refusé : %(err)s", err=_action_errors[srv.id])
    return {
        "id": srv.id, "name": srv.name, "port": srv.tcp_port, "status": status, "reason": reason,
        "up": up, "can_start": facts["docker"] and facts["exists"] and not up,
        "players": players, "names": ace_tcp_client.online_names(srv.id) if players else [],
        "info": get_running_server_info(srv.id) if up else None,
        "config": config, "active_config": get_active_config_name(srv.id), "track": _track(config),
        "next_config": get_next_config(state.get("config", ""), srv.id) if up else None,
        "auto_restart": state.get("auto_restart", False), "uptime_s": facts["uptime_s"],
        "bot": ace_tcp_client.is_connected(srv.id), "listed": logs["listed"], "errors": errors,
        "crashes_24h": sum(1 for t in crashes if now - t < 86400),
        "stats": samples.get(srv.id, {}),
    }


def snapshot(app_config) -> dict:
    from app.models import Server
    samples = _samples_cached()
    rows = []
    for srv in Server.query.filter_by(is_enabled=True).order_by(Server.sort_order, Server.id).all():
        try:
            rows.append(_server_row(srv, samples))
        except Exception as e:      # un serveur illisible ne doit pas cacher les autres
            log.exception("vue d'ensemble : serveur %s illisible", srv.id)
            rows.append({"id": srv.id, "name": srv.name, "port": srv.tcp_port, "status": "error",
                         "reason": str(e), "up": False, "can_start": False, "players": None, "names": [],
                         "errors": [], "stats": {}, "track": {}})
    for r, short in zip(rows, short_names([r["name"] for r in rows])):
        r["short"] = short
    return {
        "hours": samples[0]["hours"], "peak": samples[0]["peak"],
        "servers": rows, "machine": _machine(app_config),
        "players": sum(r["players"] or 0 for r in rows),
        "busy": sum(1 for r in rows if r["players"]),
        "up": sum(1 for r in rows if r["status"] in ("ok", "warning")),
        "problems": [r for r in rows if r["status"] in ("error", "warning")],
    }
