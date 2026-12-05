"""Police entre joueurs : rôle donné par le staff, amende de proximité, poursuites.

Une amende n'est valable que si le policier et le joueur roulent vraiment côte à côte (positions de leurs agents, vues il y a
moins de FRESH_S secondes, à moins de police_range_m). Une poursuite se termine :
- par une ARRESTATION si le suspect reste arrêté à moins de ARREST_M du policier pendant ARREST_S secondes ;
- par une FUITE si l'écart dépasse ESCAPE_M pendant ESCAPE_S secondes, ou au bout de CHASE_MAX_S.
L'état des poursuites vit en mémoire (comme les sessions) : un redémarrage du panneau les arrête, sans rien facturer.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

FRESH_S = 10.0
ARREST_M, ARREST_S, ARREST_KMH = 20.0, 5.0, 3.0
ESCAPE_M, ESCAPE_S = 1000.0, 60.0
CHASE_MAX_S = 600.0
START_RANGE_M = 300.0

_lock = threading.Lock()


@dataclass
class Chase:
    officer: str
    target: str
    started: float
    near_since: float | None = None
    far_since: float | None = None


_chases: dict[str, Chase] = {}   # clé : Steam ID du suspect


def _pos(sid: str):
    """dernière position connue du joueur (x, z, vitesse) si elle est fraîche, sinon None."""
    from . import live
    s = live._sessions.get(sid)
    if s is None or s.track.last is None or time.monotonic() - s.seen > FRESH_S:
        return None
    return s.track.last["x"], s.track.last["z"], s.track.last["speed"]


def distance(a: str, b: str) -> float | None:
    pa, pb = _pos(a), _pos(b)
    if pa is None or pb is None:
        return None
    return math.hypot(pa[0] - pb[0], pa[1] - pb[1])


def is_police(p) -> bool:
    return p is not None and p.role == "police" and not p.frozen


def give_fine(officer_sid: str, target_sid: str, amount: int, why: str) -> str:
    """'ok', 'not_police', 'unknown', 'amount', 'far' (pas côte à côte), 'self'."""
    from . import economy
    officer, target = economy.player(officer_sid), economy.player(target_sid)
    if not is_police(officer):
        return "not_police"
    if target is None or not target.consented():
        return "unknown"
    if officer_sid == target_sid:
        return "self"
    cfg = economy.load_config()
    if not 0 < int(amount) <= int(cfg["police_fine_max"]):
        return "amount"
    d = distance(officer_sid, target_sid)
    if d is None or d > float(cfg["police_range_m"]):
        return "far"
    why = (why or "").strip()[:80] or "—"
    economy.fine(target_sid, "police", int(amount), 0, detail=why, issuer=officer.name[:60])
    economy.message(target_sid, "fine_police", officer=officer.name, amount=int(amount), why=why)
    economy.message(officer_sid, "police_issued", who=target.name, amount=int(amount))
    return "ok"


def start_chase(officer_sid: str, target_sid: str) -> str:
    """'ok', 'not_police', 'unknown', 'far', 'busy' (déjà poursuivi), 'self'."""
    from . import economy
    officer, target = economy.player(officer_sid), economy.player(target_sid)
    if not is_police(officer):
        return "not_police"
    if target is None or not target.consented():
        return "unknown"
    if officer_sid == target_sid:
        return "self"
    d = distance(officer_sid, target_sid)
    if d is None or d > START_RANGE_M:
        return "far"
    with _lock:
        if target_sid in _chases:
            return "busy"
        _chases[target_sid] = Chase(officer_sid, target_sid, time.monotonic())
    economy.message(target_sid, "chase_start", officer=officer.name)
    economy.message(officer_sid, "chase_started", who=target.name)
    return "ok"


def tick(sid: str) -> None:
    """réévalue les poursuites où ce joueur est suspect ou policier (appelé à chaque envoi de télémétrie)."""
    from . import economy
    now = time.monotonic()
    with _lock:
        mine = [c for c in _chases.values() if sid in (c.officer, c.target)]
    for c in mine:
        d = distance(c.officer, c.target)
        tgt = _pos(c.target)
        end = None
        if d is not None and tgt is not None and d <= ARREST_M and tgt[2] < ARREST_KMH:
            c.near_since = c.near_since or now
            if now - c.near_since >= ARREST_S:
                end = "arrest"
        else:
            c.near_since = None
        if d is None or d > ESCAPE_M:
            c.far_since = c.far_since or now
            if now - c.far_since >= ESCAPE_S:
                end = end or "escape"
        else:
            c.far_since = None
        if now - c.started > CHASE_MAX_S:
            end = end or "escape"
        if end is None:
            continue
        with _lock:
            if _chases.get(c.target) is not c:
                continue
            del _chases[c.target]
        officer, target = economy.player(c.officer), economy.player(c.target)
        on, tn = officer.name if officer else "?", target.name if target else "?"
        if end == "arrest":
            amount = int(economy.load_config()["police_arrest_fine"])
            economy.fine(c.target, "police", amount, 0, detail="arrestation", issuer=on[:60])
            economy.message(c.target, "chase_arrest", officer=on, amount=amount)
            economy.message(c.officer, "chase_arrested", who=tn)
        else:
            economy.message(c.target, "chase_escape")
            economy.message(c.officer, "chase_escaped", who=tn)


def jumped(sid: str) -> None:
    """saut de position (retour au stand, reconnexion, changement de voiture) pendant une poursuite (décision du 05/12) :
    suspect = délit de fuite, amende et points ; policier = poursuite abandonnée, sans suite pour le suspect."""
    from . import economy
    with _lock:
        c = next((c for c in _chases.values() if sid in (c.officer, c.target)), None)
        if c is None:
            return
        del _chases[c.target]
    officer, target = economy.player(c.officer), economy.player(c.target)
    on, tn = officer.name if officer else "?", target.name if target else "?"
    if sid == c.target:
        cfg = economy.load_config()
        amount, points = int(cfg["police_flee_fine"]), int(cfg["police_flee_points"])
        economy.fine(c.target, "police", amount, points, detail="délit de fuite", issuer=on[:60])
        economy.message(c.target, "chase_flee", officer=on, amount=amount, points=points)
        economy.message(c.officer, "chase_fled", who=tn)
    else:
        economy.message(c.target, "chase_dropped", officer=on)
        economy.message(c.officer, "chase_dropped_self", who=tn)


def chase_of(sid: str) -> dict | None:
    """poursuite en cours pour la carte du staff et le téléphone."""
    with _lock:
        for c in _chases.values():
            if sid in (c.officer, c.target):
                return dict(officer=c.officer, target=c.target, role="officer" if sid == c.officer else "target")
    return None
