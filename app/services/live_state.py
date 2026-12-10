"""
Parsing des logs ACE EVO en temps réel → état de session courant
(pilotes connectés, tours, secteurs, leaderboard).

Extrait de app/routes/live.py pour séparer la logique métier (parsing/état)
de la couche route (HTTP/SSE).
"""
import logging
import os
import re
import threading
import time

log = logging.getLogger(__name__)

_DEPLOY_MODE = os.environ.get("DEPLOY_MODE", "native")
_CONTAINER   = os.environ.get("ACESERVER_CONTAINER_NAME", "ace-server")

# ── Log parsers ───────────────────────────────────────────────────────────────

_RE_TS      = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\]')
# connect : capture steam_id, car_model, car_id (optionnel)
_RE_CONNECT = re.compile(
    r'^\[[^\]]*\] \[gameplay\] \[info\] (\d+) connected \([^)]+\) on car ([^,\s]+)'
    r'(?:, with new carId ([0-9a-f-]+))?'
)
# Capture car_id depuis Car [<uuid>] pour fallback si connect ne matche pas
_RE_DRIVER  = re.compile(r'^\[[^\]]*\] \[server\] \[info\] Car \[([0-9a-f-]+)\] #(\d+) for driver (.+?) \[(\d+)\]')
_RE_PLAYERS = re.compile(r'^\[[^\]]*\] \[server\] \[info\] Server updated: (\d+) players')
_RE_DISCONN = re.compile(r'^\[[^\]]*\] \[gameplay\] \[info\] (\d+) [Dd]isconnected')
# Format apparu en 0.9.0 : "Disconnected carId X", sans steam_id — résolu via car_to_steam.
from app.services.lap_recovery import GONE_BODY as _GONE_BODY
_RE_DISCONN_CAR = re.compile(r'^\[[^\]]*\] \[(?:gameplay|server)\] \[info\] ' + _GONE_BODY)
_RE_SPLIT   = re.compile(r'^\[[^\]]*\] \[gameplay\] \[info\] Outplap split')
_RE_NEWLAP  = re.compile(r'^\[[^\]]*\] \[gameplay\] \[info\] New lap carId ([0-9a-f-]+): (\d+:\d+\.\d+)')
# Le préfixe "[TimelineMessage] " est apparu avec la mise à jour 0.9.0 du serveur
# (build 0.8.1 -> 0.9.0) — optionnel pour rester compatible avec les deux formats.
_RE_SECTORC = re.compile(
    r'^\[[^\]]*\] \[gameplay\] \[info\] (?:\[TimelineMessage\] )?Split completed for car ([0-9a-f-]+): \((\d+) ms, splitindex (\d+)\)'
)


from app.services import session_tracker as _session_tracker
from app.services import collisions as _collisions


def _parse_lapstr(s: str) -> int:
    """'2:33.982' → millisecondes."""
    try:
        parts = s.split(':')
        mins  = int(parts[0])
        rest  = parts[1].split('.')
        secs  = int(rest[0])
        ms    = int(rest[1]) if len(rest) > 1 else 0
        return mins * 60000 + secs * 1000 + ms
    except Exception:
        return 0


def fmt_ms(ms: int | None) -> str | None:
    if not ms:
        return None
    m   = ms // 60000
    s   = (ms % 60000) // 1000
    rem = ms % 1000
    return f"{m}:{s:02d}.{rem:03d}"


def fmt_sector(ms: int | None) -> str | None:
    if not ms:
        return None
    s  = ms // 1000
    cs = ms % 1000
    return f"{s}.{cs:03d}"


def parse_line(line: str) -> dict | None:
    ts_m = _RE_TS.match(line)
    ts   = ts_m.group(1) if ts_m else ""

    if m := _RE_CONNECT.search(line):
        return {"type": "connect", "ts": ts,
                "steam_id": m.group(1), "car_raw": m.group(2),
                "car_id": m.group(3) or ""}
    if m := _RE_DRIVER.search(line):
        return {"type": "driver", "ts": ts,
                "car_id": m.group(1), "num": m.group(2),
                "name": m.group(3), "steam_id": m.group(4)}
    if m := _RE_DISCONN.search(line):
        return {"type": "disconnect", "ts": ts, "steam_id": m.group(1)}
    if m := _RE_PLAYERS.search(line):
        return {"type": "players", "ts": ts, "count": int(m.group(1))}
    if _RE_SPLIT.search(line):
        return {"type": "split", "ts": ts}
    return None


def container_name(server_id: int) -> str:
    """Retourne le nom du container Docker pour le server_id donné."""
    if server_id == 1:
        return _CONTAINER
    try:
        from app.models import Server
        from app.services.database import db
        srv = db.session.get(Server, server_id)
        if srv and srv.container_name:
            return srv.container_name
    except Exception as _e:
        log.debug("Impossible de récupérer le container_name pour server_id=%s : %s", server_id, _e)
    return _CONTAINER


# Tampon incrémental des logs Docker : relire 24 h de logs (plusieurs Mo) à chaque rafraîchissement
# prenait ~8-12 s sur un serveur qui tourne depuis longtemps. On garde les lignes déjà lues et on ne
# redemande à Docker que les nouvelles (par horodatage Docker, à largeur fixe).
_log_buffers: dict[int, dict] = {}
_log_buffers_lock = threading.Lock()


def _docker_log_lines(server_id: int, since_hours: int) -> list[str]:
    import time as _time
    from app.services.process_manager import _get_docker_client
    container = _get_docker_client().containers.get(container_name(server_id))
    now = _time.time()
    since_ts = int(now) - since_hours * 3600
    with _log_buffers_lock:
        buf = _log_buffers.get(server_id)
        if buf is None or buf["container"] != container.id or since_ts < buf["covers_from"] - 5:
            buf = _log_buffers[server_id] = {"container": container.id, "covers_from": since_ts,
                                             "last": "", "entries": []}
        fetch_from = since_ts if not buf["last"] else int(_time_from_docker(buf["last"]) or since_ts)
        text = _fetch_docker_logs(container, fetch_from, first=not buf["last"])
        last = buf["last"]
        for line in text.splitlines():
            ts, _, rest = line.partition(" ")
            if len(ts) < 20 or not ts.endswith("Z"):
                continue                       # ligne sans horodatage Docker (ne devrait pas arriver)
            if ts <= last:
                continue                       # déjà dans le tampon (chevauchement d'une seconde)
            buf["entries"].append((ts, rest))
            buf["last"] = last = ts
        # fenêtre glissante : on oublie ce qui sort de la période demandée
        cutoff = _docker_ts(now - since_hours * 3600)
        if buf["entries"] and buf["entries"][0][0] < cutoff:
            import bisect
            i = bisect.bisect_left(buf["entries"], (cutoff,))
            del buf["entries"][:i]
            buf["covers_from"] = max(buf["covers_from"], since_ts)
        wanted = _docker_ts(since_ts)
        return [rest for ts, rest in buf["entries"] if ts >= wanted]


_TAIL_FIRST, _TAIL_NEXT = 300_000, 20_000


def _fetch_docker_logs(container, since: int, first: bool) -> str:
    """Logs depuis ``since``. Docker relit TOUT le fichier pour filtrer par date (~11 s pour 50 000 lignes) ;
    avec ``tail`` il lit depuis la fin (~0,02 s). Si le tail est saturé, des lignes ont pu manquer : on
    retombe alors sur la lecture complète."""
    tail = _TAIL_FIRST if first else _TAIL_NEXT
    raw = container.logs(stream=False, since=since, timestamps=True, tail=tail)
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else b"".join(raw).decode("utf-8", errors="replace")
    if text.count("\n") + 1 >= tail:
        raw = container.logs(stream=False, since=since, timestamps=True)
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else b"".join(raw).decode("utf-8", errors="replace")
    return text


def _docker_ts(epoch: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000000Z")


def _time_from_docker(ts: str) -> float | None:
    from calendar import timegm
    from datetime import datetime
    try:
        return timegm(datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").timetuple())
    except ValueError:
        return None


def iter_log_lines(since_hours: int = 12, server_id: int = 1):
    """Yield log lines. docker_split → Docker SDK (tampon incrémental) ; native → log file."""
    if _DEPLOY_MODE == "docker_split":
        try:
            lines = _docker_log_lines(server_id, since_hours)
            if lines:
                yield "\n".join(lines)
        except Exception as e:
            log.warning("live: docker logs error (server=%d): %s", server_id, e)
    else:
        from app.services.process_manager import _log_file
        try:
            with open(_log_file(server_id), encoding="utf-8", errors="replace") as f:
                yield from f
        except Exception as e:
            log.warning("live: log file error (server=%d): %s", server_id, e)




# ── Horloge des logs ──────────────────────────────────────────────────────────

_clock_cache: dict[int, tuple[float, float]] = {}     # server_id → (mesuré à, décalage en s)
_CLOCK_TTL = 600.0


def log_clock_offset(server_id: int = 1) -> float:
    """Secondes à ajouter à un horodatage de log (lu comme UTC) pour obtenir l'heure UTC réelle.

    Les logs du serveur de jeu sont horodatés à l'heure du conteneur, sans fuseau. En mode
    docker_split on compare la dernière ligne à l'horodatage UTC que Docker lui associe ; en mode
    natif (fichier de log) les horodatages sont à l'heure locale de la machine."""
    now = time.monotonic()
    cached = _clock_cache.get(server_id)
    if cached and now - cached[0] < _CLOCK_TTL:
        return cached[1]
    offset = 0.0
    try:
        if _DEPLOY_MODE == "docker_split":
            from datetime import datetime, timezone
            from app.services.process_manager import _get_docker_client
            raw = _get_docker_client().containers.get(container_name(server_id)).logs(tail=3, timestamps=True)
            for line in reversed(raw.decode("utf-8", errors="replace").splitlines()):
                # « 2026-10-13T17:20:23.308000000Z [2026-10-13 19:20:23.308] … »
                dm = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.\d+Z \[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
                if dm:
                    docker_utc = datetime.strptime(dm.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
                    log_naive = datetime.strptime(dm.group(2), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                    offset = round((docker_utc - log_naive).total_seconds() / 900.0) * 900.0
                    break
        else:
            offset = float(-time.localtime().tm_gmtoff)
    except Exception as e:
        log.debug("live: décalage d'horloge des logs inconnu (server=%d) : %s", server_id, e)
    _clock_cache[server_id] = (now, offset)
    return offset


# ── Build current session state ───────────────────────────────────────────────

_state_cache: dict[int, tuple[float, dict]] = {}
_state_cache_lock = threading.Lock()
_STATE_TTL = 12.0  # seconds — au-dessus des 10s de poll client (timing.html) pour que le cache serve vraiment
# Plafond de sécurité : les pilotes connectés ne sont identifiés qu'une fois dans les logs
# (ligne "connected", jamais réémise) — réduire la fenêtre sous started_at pourrait faire
# disparaître un pilote toujours connecté. On borne donc au démarrage du serveur, avec ce
# plafond pour les serveurs qui tournent sans interruption depuis plus de 24h.
_MAX_SCAN_HOURS = 24


def build_state_cached(server_id: int = 1) -> dict:
    """Returns a cached build_state() result, re-parsed at most every _STATE_TTL seconds."""
    now = time.monotonic()
    with _state_cache_lock:
        cached = _state_cache.get(server_id)
        if cached and now - cached[0] < _STATE_TTL:
            return cached[1]
    state = build_state(server_id)
    with _state_cache_lock:
        _state_cache[server_id] = (now, state)
    return state


def build_state(server_id: int = 1) -> dict:
    """Parse recent logs → drivers connectés, events, leaderboard avec historique tours/secteurs."""
    car_to_steam:    dict[str, str]   = {}
    pending_connect: dict[str, dict]  = {}
    drivers:         dict[str, dict]  = {}
    # Ordered timeline per car: {"type":"sector","idx":N,"ms":M} | {"type":"lap","ms":M}
    car_timeline:    dict[str, list]  = {}
    events:          list[dict]       = []
    player_count = 0

    from app.services.process_manager import get_server_raw_state
    started_at = get_server_raw_state(server_id).get("started_at")
    if started_at:
        elapsed_hours = (time.time() - started_at) / 3600
        since_hours = max(1, min(_MAX_SCAN_HOURS, int(elapsed_hours) + 1))
    else:
        since_hours = _MAX_SCAN_HOURS

    session_state: dict | None = None
    coll_state = _collisions.new_state()
    last_log_ts = ""

    for raw_line in iter_log_lines(since_hours=since_hours, server_id=server_id):
        for line in raw_line.splitlines():
            if ts_m := _RE_TS.match(line):
                last_log_ts = ts_m.group(1)
                if sev := _session_tracker.parse_event(line, last_log_ts):
                    session_state = _session_tracker.apply_event(session_state, sev)
                    continue
            if cev := _collisions.parse_line(line):
                _collisions.apply_event(coll_state, cev, last_log_ts,
                                        _session_tracker.log_epoch(last_log_ts))
                if cev["type"] == "collision":
                    continue
            if m := _RE_NEWLAP.search(line):
                car_id = m.group(1)
                lap_ms = _parse_lapstr(m.group(2))
                if lap_ms > 0:
                    car_timeline.setdefault(car_id, []).append({"type": "lap", "ms": lap_ms})
                    _collisions.note_lap(coll_state, car_id)
                continue

            if m := _RE_SECTORC.search(line):
                car_timeline.setdefault(m.group(1), []).append(
                    {"type": "sector", "idx": int(m.group(3)), "ms": int(m.group(2))}
                )
                continue

            if m := _RE_DISCONN_CAR.search(line):
                sid = car_to_steam.get(m.group(1))
                if sid and sid in drivers:   # un seul départ si le serveur écrit les deux formats
                    driver = drivers.pop(sid, {})
                    events.append({"type": "disconnect", "ts": "",
                                    "name": driver.get("name", sid)})
                continue

            ev = parse_line(line)
            if not ev:
                continue

            t = ev["type"]
            if t == "connect":
                pending_connect[ev["steam_id"]] = ev
                if ev.get("car_id"):
                    car_to_steam[ev["car_id"]] = ev["steam_id"]
            elif t == "driver":
                sid    = ev["steam_id"]
                pc     = pending_connect.pop(sid, {})
                car_id = pc.get("car_id") or ev.get("car_id", "")
                car_raw = pc.get("car_raw", "")
                if car_id:
                    car_to_steam[car_id] = sid
                drivers[sid] = {
                    "steam_id":  sid,
                    "name":      ev["name"],
                    "num":       ev["num"],
                    "car_raw":   car_raw,
                    "car_id":    car_id,
                    "joined_ts": pc.get("ts") or ev["ts"],
                }
                events.append({"type": "connect", "ts": ev["ts"],
                                "name": ev["name"], "car_raw": car_raw})
            elif t == "disconnect":
                sid = ev["steam_id"]
                driver = drivers.pop(sid, {})
                events.append({"type": "disconnect", "ts": ev["ts"],
                                "name": driver.get("name", sid)})
            elif t == "players":
                player_count = ev["count"]
                if player_count == 0:
                    # Server restarted or session ended — start fresh
                    drivers.clear()
                    pending_connect.clear()
                    car_to_steam.clear()
                    car_timeline.clear()
            elif t == "split":
                events.append({"type": "split", "ts": ev["ts"]})

    def _car_laps(car_id: str):
        """Returns (laps_list, curr_s1_ms, curr_s2_ms).
        Sectors preceding each lap completion are assigned to that lap.
        Remaining sectors = current in-progress lap.
        """
        laps: list[dict] = []
        pending: list[dict] = []
        for ev in car_timeline.get(car_id, []):
            if ev["type"] == "sector":
                pending.append(ev)
            else:
                s1 = next((s["ms"] for s in pending if s["idx"] == 0), None)
                s2 = next((s["ms"] for s in pending if s["idx"] == 1), None)
                lms = ev["ms"]
                s3  = (lms - s1 - s2) if (s1 is not None and s2 is not None) else None
                laps.append({
                    "lap_num": len(laps) + 1,
                    "lap_ms":  lms, "lap_str": fmt_ms(lms),
                    "s1_ms":   s1,  "s1_str":  fmt_sector(s1),
                    "s2_ms":   s2,  "s2_str":  fmt_sector(s2),
                    "s3_ms":   s3,  "s3_str":  fmt_sector(s3),
                })
                pending = []
        curr_s1 = next((s["ms"] for s in pending if s["idx"] == 0), None)
        curr_s2 = next((s["ms"] for s in pending if s["idx"] == 1), None)
        return laps, curr_s1, curr_s2

    # ── Leaderboard ──────────────────────────────────────────────────────────
    leaderboard = []
    for _steam_sid, d in drivers.items():
        laps, cs1, cs2 = _car_laps(d.get("car_id", ""))
        lap_times = [l["lap_ms"] for l in laps if l["lap_ms"]]
        best_ms   = min(lap_times, default=None)
        last_ms   = laps[-1]["lap_ms"] if laps else None
        # Personal best par secteur (min individuel, pas forcément du meilleur tour)
        pb_s1_ms  = min((l["s1_ms"] for l in laps if l.get("s1_ms")), default=None)
        pb_s2_ms  = min((l["s2_ms"] for l in laps if l.get("s2_ms")), default=None)
        pb_s3_ms  = min((l["s3_ms"] for l in laps if l.get("s3_ms")), default=None)
        leaderboard.append({
            **d,
            "laps":         laps,
            "lap_count":    len(laps),
            "best_lap_ms":  best_ms,
            "best_lap_str": fmt_ms(best_ms),
            "last_lap_ms":  last_ms,
            "last_lap_str": fmt_ms(last_ms),
            # Personal bests secteur (pour coloration violet/vert)
            "pb_s1_ms": pb_s1_ms, "pb_s1_str": fmt_sector(pb_s1_ms),
            "pb_s2_ms": pb_s2_ms, "pb_s2_str": fmt_sector(pb_s2_ms),
            "pb_s3_ms": pb_s3_ms, "pb_s3_str": fmt_sector(pb_s3_ms),
            # Secteurs du tour en cours
            "curr_s1_ms": cs1, "curr_s1_str": fmt_sector(cs1),
            "curr_s2_ms": cs2, "curr_s2_str": fmt_sector(cs2),
        })

    leaderboard.sort(key=lambda x: (x["best_lap_ms"] is None, x["best_lap_ms"] or 0))

    # Merge lap_invalid depuis le client TCP (keyed by steam_id)
    try:
        from app.services.ace_tcp_client import get_leaderboard as _tcp_lb
        tcp_by_sid = {e["steam_id"]: e for e in _tcp_lb(server_id)}
        for entry in leaderboard:
            tcp = tcp_by_sid.get(entry["steam_id"], {})
            entry["lap_invalid"] = tcp.get("lap_invalid", False)
    except Exception as _e:
        log.debug("lap_invalid merge skipped : %s", _e)

    leader_ms = leaderboard[0]["best_lap_ms"] if leaderboard and leaderboard[0]["best_lap_ms"] else None
    for entry in leaderboard:
        if leader_ms and entry["best_lap_ms"]:
            gap = entry["best_lap_ms"] - leader_ms
            entry["gap_str"] = f"+{fmt_ms(gap)}" if gap > 0 else "—"
        else:
            entry["gap_str"] = None

    # Session bests (meilleur secteur tous pilotes confondus)
    sess_s1 = min((e["pb_s1_ms"] for e in leaderboard if e.get("pb_s1_ms")), default=None)
    sess_s2 = min((e["pb_s2_ms"] for e in leaderboard if e.get("pb_s2_ms")), default=None)
    sess_s3 = min((e["pb_s3_ms"] for e in leaderboard if e.get("pb_s3_ms")), default=None)

    return {
        "drivers":      list(drivers.values()),
        "leaderboard":  leaderboard,
        "events":       events[-50:],
        "player_count": player_count,
        "sess_s1_ms":   sess_s1,
        "sess_s2_ms":   sess_s2,
        "sess_s3_ms":   sess_s3,
        "collisions_raw": coll_state,
        "session_raw":  session_state,     # voir session_tracker.describe()
        "log_clock_offset_s": log_clock_offset(server_id) if (session_state or coll_state["events"]) else 0.0,
    }
