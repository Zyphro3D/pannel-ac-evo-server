"""Reprise des tours depuis le journal du serveur de jeu, au démarrage du panel.

Ajoute les tours absents de la base et retrouve la validité quand le journal la prouve : avant chaque
course, la grille « STARTING GRID (best) » donne le meilleur temps VALIDE de qualif de chaque pilote
(35791:23.647 s'il n'en a aucun). Même temps = tour valide ; tour de cette qualif plus rapide = invalide.
Le reste garde lap_flags NULL (inconnu) : affiché à part, jamais classé sans validation.
"""
import logging
import re
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

_LINE    = re.compile(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)[^\]]*\] \[(?:gameplay|server)\] \[info\] (.*)$')
_DRIVER  = re.compile(r'^Car \[([0-9a-f-]+)\] #\d+ for driver (.+?) \[(\d+)\]')
_CONNECT = re.compile(r'^(\d+) connected \([^)]+\) on car ([^,\s]+), with new carId ([0-9a-f-]+)')
_LAP     = re.compile(r'^New lap carId ([0-9a-f-]+): (\d+):(\d+)\.(\d{3})')
_GRID    = re.compile(r'^STARTING GRID \(best\): #\d+ - \[\d+\] (.*?)\s*\((\d+):(\d+)\.(\d{3})\)\s*$')
_SESSION = re.compile(r'^(?:TimeAttackRemote|InstantRaceRemote) (\w+) created')
_SPLIT   = re.compile(r'^On Split start \w+ end (\w+) id (\d+) splittime (\d+)')
# Départ d'une voiture, texte après « [date] [catégorie] [info] » : « Disconnected carId X » (0.9) ou
# « [C:2|G:0] [RemoteGameMode][X] disconnectCar » (serveur 0.10, seule trace du départ). Partagé avec
# live_state et ace_tcp_client.
GONE_BODY = r'(?:Disconnected carId |(?:\[[^\]]*\] )?\[RemoteGameMode\]\[)([0-9a-f-]+)(?:\] disconnectCar|\s*$)'
_GONE    = re.compile('^' + GONE_BODY)
_NAME    = re.compile(r'^"name": "(.*)",?$')
_EVENT   = re.compile(r'^"event_name": "(.*)",?$')
_MAX_AGE = timedelta(days=60)           # bien en deçà de l'archivage : un tour archivé ne revient jamais en double
_WINDOW  = timedelta(hours=16)          # décalage horaire possible entre le journal et la base


def _ms(minutes, seconds, millis) -> int:
    return int(minutes) * 60000 + int(seconds) * 1000 + int(millis)


def _sectors(splits: list, total: int) -> tuple:
    """Secteurs du tour qui vient de finir. Les lignes de secteur ne disent pas quelle voiture : on garde la
    seule combinaison dont la somme donne le temps du tour (à 2 ms d'arrondi près) et dont les heures de
    passage collent (à 2 s près), sinon rien. splits = [(heure, fin de tour, numéro, ms)]."""
    none = (None, None, None)
    if not splits or not splits[-1][1] or splits[-1][2] not in (1, 2):
        return none
    end, _fin, last_id, last = splits[-1]

    def passed(idx, after_ms):
        return [s for at, _f, i, s in splits[:-1]
                if i == idx and abs((end - at).total_seconds() * 1000 - after_ms) <= 2000]
    if last_id == 1:
        found = {(s, last, None) for s in passed(0, last) if abs(s + last - total) <= 2}
    else:
        found = {(s0, s1, last) for s1 in passed(1, last) for s0 in passed(0, last + s1)
                 if abs(s0 + s1 + last - total) <= 2}
    return found.pop() if len(found) == 1 else none


def parse_log(lines) -> list[dict]:
    """Tours du journal : at, steam_id, nickname, car, ms, track (nom), event (nom de l'épreuve), flags."""
    drivers, cars, laps, quali, splits = {}, {}, [], [], []
    track = event = ""
    in_def = in_track = in_quali = False
    for line in lines:
        m = _LINE.match(line)
        if not m:
            continue
        at, text = m.group(1), m.group(2).strip()
        if text == "Season Definition":
            in_def, in_track, track, event = True, False, "", ""
        elif in_def:
            # première session de la définition : circuit puis épreuve
            if text.startswith('"track_content_data"'):
                in_track = True
            elif in_track and not track and (n := _NAME.match(text)):
                track = n.group(1)
            elif track and (e := _EVENT.match(text)):
                event, in_def = e.group(1), False
        elif d := _DRIVER.match(text):
            drivers[d.group(1)] = (d.group(3), d.group(2).strip())
        elif d := _CONNECT.match(text):
            cars[d.group(3)] = d.group(2)
        elif s := _SESSION.match(text):
            in_quali = s.group(1) == "Qualifying"
            if in_quali:
                quali = []
        elif (g := _GONE.match(text)) and in_quali:
            # parti avant la fin : son temps officiel peut avoir été effacé, il ne prouve plus rien contre lui
            for lap in quali:
                if lap["car_id"] == g.group(1):
                    lap["left"] = True
        elif p := _SPLIT.match(text):
            splits.append((datetime.strptime(at, "%Y-%m-%d %H:%M:%S"), p.group(1) == "true", int(p.group(2)), int(p.group(3))))
            del splits[:-300]           # plusieurs tours d'une grille complète
        elif n := _LAP.match(text):
            steam_id, nickname = drivers.get(n.group(1), ("", ""))
            car = cars.get(n.group(1), "")
            if steam_id and car and track:
                lap = {"at": datetime.strptime(at, "%Y-%m-%d %H:%M:%S"), "steam_id": steam_id, "nickname": nickname,
                       "car": car, "ms": _ms(*n.groups()[1:]), "track": track, "event": event, "flags": None,
                       "car_id": n.group(1), "left": False}
                lap["sectors"] = _sectors(splits, lap["ms"])
                laps.append(lap)
                if in_quali:
                    quali.append(lap)
        elif g := _GRID.match(text):
            best = _ms(*g.groups()[1:])
            for lap in quali:
                if lap["nickname"] != g.group(1).strip():
                    continue
                if lap["ms"] == best:
                    lap["flags"] = 2
                elif lap["ms"] < best and not lap["left"]:
                    lap["flags"] = 1
    return laps


def _track_value(track_metas, track: str, event: str) -> str:
    """track_value = « circuit|tracé|épreuve|longueur ». Épreuve exacte, sinon tracé en début d'épreuve."""
    same = [t for t in track_metas if t.track_name == track]
    for t in same:
        if t.track_value.split("|")[2:3] == [event]:
            return t.track_value
    starts = [t for t in same if t.layout and event.lower().startswith(t.layout.lower())]
    return max(starts, key=lambda t: len(t.layout)).track_value if starts else ""


def match_session_results() -> int:
    """Validité des tours inconnus présents dans un résultat de session (même pilote, même temps).
    À appeler dans un contexte d'application."""
    from app.models import LapRecord, SessionResult
    from app.services.database import db
    from app.services.results_parser import get_parsed
    unknown: dict[tuple, list] = {}
    for lap in LapRecord.query.filter(LapRecord.lap_flags.is_(None)):
        unknown.setdefault((lap.steam_id, lap.lap_time_ms), []).append(lap)
    if not unknown:
        return 0
    done = 0
    for r in SessionResult.query.yield_per(100):
        try:
            standings = get_parsed(r).get("standings", [])
        except Exception:
            continue
        for d in standings:
            for lap in d.get("all_laps", []):
                for row in unknown.get((str(d.get("player_id") or ""), lap["time_ms"]), []):
                    if (row.lap_flags is None and lap["flags"]
                            and timedelta(0) <= r.received_at - row.recorded_at < timedelta(hours=26)):
                        row.lap_flags = lap["flags"]
                        done += 1
    db.session.commit()
    return done


def recover(app, server_id: int, lines) -> dict:
    """Applique le journal à la base. Sans effet la deuxième fois."""
    laps = parse_log(lines)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    stats = {"lus": len(laps), "ajoutés": 0, "validité trouvée": 0, "circuit inconnu": 0}
    with app.app_context():
        from app.models import LapRecord, TrackMeta
        from app.services.database import db
        metas = TrackMeta.query.all()
        for lap in laps:
            # les toutes dernières minutes appartiennent au suivi en direct
            if not now - _MAX_AGE < lap["at"] < now - timedelta(minutes=5):
                continue
            rows = (LapRecord.query.filter_by(server_id=server_id, steam_id=lap["steam_id"], lap_time_ms=lap["ms"])
                    .filter(LapRecord.recorded_at.between(lap["at"] - _WINDOW, lap["at"] + _WINDOW)).all())
            if not rows:
                track_value = _track_value(metas, lap["track"], lap["event"])
                if not track_value:
                    stats["circuit inconnu"] += 1
                    continue
                db.session.add(LapRecord(server_id=server_id, steam_id=lap["steam_id"], nickname=lap["nickname"][:100],
                                         car=lap["car"], track_value=track_value, lap_time_ms=lap["ms"],
                                         lap_flags=lap["flags"], recorded_at=lap["at"], sector1_ms=lap["sectors"][0],
                                         sector2_ms=lap["sectors"][1], sector3_ms=lap["sectors"][2]))
                stats["ajoutés"] += 1
            else:
                for r in rows:
                    if r.sector1_ms is None and lap["sectors"][0]:
                        r.sector1_ms, r.sector2_ms, r.sector3_ms = lap["sectors"]
                    if r.lap_flags is None and lap["flags"] is not None:
                        r.lap_flags = lap["flags"]
                        stats["validité trouvée"] += 1
        db.session.commit()
        stats["validité trouvée"] += match_session_results()
        from app.routes.leaderboard import invalidate_circuits_cache
        invalidate_circuits_cache()
    log.info("reprise des tours (server=%s) : %s", server_id, stats)
    return stats
