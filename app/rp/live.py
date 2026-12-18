"""État RP en direct (mémoire vive, un seul processus comme le reste du panneau) : une session par joueur qui envoie sa télémétrie.

ingest() fait tourner moteur, règles et métiers sur un lot d'échantillons, applique les effets en base et renvoie l'état du
« téléphone » (solde, mission, amendes, messages à dire). Les positions ne sont gardées qu'ici, 60 s au plus, pour la carte du staff.
"""

from __future__ import annotations

import random
import threading
import time
from collections import deque

from app.services.database import db

from . import adapters, economy, missions, rules
from .engine import PlayerTrack, Zone
from .models import RpMessage, RpMission, RpPlayer, RpZone, _utcnow
from .rules import PlayerRules

TRAIL_S = 60.0
IDLE_S = 90.0
OFFER_EVERY_S = 20.0

_lock = threading.Lock()
_sessions: dict[str, "Session"] = {}
_alive: dict[str, float] = {}   # dernier signe de vie de ZCoach, mode RP actif
_zones_cache: dict = {"at": 0.0, "zones": []}


def zones(refresh: bool = False) -> list[Zone]:
    if refresh or time.monotonic() - _zones_cache["at"] > 10:
        rows = RpZone.query.filter_by(enabled=True).all()
        _zones_cache.update(at=time.monotonic(),
                            zones=[Zone(r.id, r.kind, r.name, r.x, r.z, r.r, dict(r.params, _server=r.server_id)) for r in rows])
    return _zones_cache["zones"]


def invalidate_zones() -> None:
    _zones_cache["at"] = 0.0


class Session:
    def __init__(self, steam_id: str):
        self.steam_id = steam_id
        self.lock = threading.Lock()
        self.track = PlayerTrack(zones())
        self.rules = PlayerRules(economy.load_config())
        self.missions: list[missions.Mission] = []   # offres, missions choisies et en cours (plusieurs à la fois, demande du 11/12/2026)
        self.loaded = False
        self.last_offer = -1e9
        self.trail: deque = deque()
        self.seen = time.monotonic()
        self.owned: set[str] = set()
        self.owned_at = 0.0
        self.srv_t = 0.0          # dernier temps (horloge du serveur) donné à un échantillon
        self.auto_missions = True  # la 1re offre démarre seule à son départ (réglage de ZCoach, envoyé à chaque /me)


def session(steam_id: str) -> Session:
    with _lock:
        s = _sessions.get(steam_id)
        if s is None:
            s = _sessions[steam_id] = Session(steam_id)
        return s


def drop(steam_id: str) -> None:
    with _lock:
        _sessions.pop(steam_id, None)
        _alive.pop(steam_id, None)


def mark_alive(steam_id: str) -> None:
    """ZCoach vient de se signaler avec le mode RP actif (télémétrie, ou simple signe de vie à l'arrêt)."""
    _alive[steam_id] = time.monotonic()


def is_alive(steam_id: str, within: float) -> bool:
    at = _alive.get(steam_id)
    return at is not None and time.monotonic() - at <= within


def current_car(steam_id: str, within: float) -> str | None:
    """voiture conduite d'après une télémétrie récente, sinon None."""
    s = _sessions.get(steam_id)
    return s.track.car if s is not None and time.monotonic() - s.seen <= within else None


def _mission_from_db(row: RpMission, now: float) -> missions.Mission | None:
    zs = {z.id: z for z in zones()}
    a, b = zs.get(row.pickup_id), zs.get(row.dropoff_id)
    if a is None or b is None:
        return None
    m = missions.Mission(row.id, row.kind, a, b, row.reward, row.deadline_s, offered_at=now, state=row.state,
                         shocks=row.shocks or 0, harsh=row.harsh or 0)
    if row.state == "active":
        m.started_at = now  # après un redémarrage du panneau, le délai repart : jamais d'échec injuste
    return m


def rebase(samples: list[dict], now: float, floor: float) -> list[dict]:
    """temps des échantillons recalés sur l'horloge du serveur : le dernier = réception, les autres gardent leurs écarts
    (tels que mesurés par l'agent) sans jamais remonter avant le lot précédent. Un agent ne peut donc pas faire passer le temps
    plus vite que le vrai (délais, offres, plafond horaire), ni bloquer le moteur avec une horloge qui recule (PC redémarré)."""
    ordered = sorted(samples, key=lambda s: s["t"])
    last = ordered[-1]["t"]
    out, prev = [], floor
    for s in ordered:
        t = max(now - (last - s["t"]), prev + 0.01)
        out.append(dict(s, t=min(t, now)))
        prev = out[-1]["t"]
    return [s for s in out if s["t"] > floor]


def _sweep() -> None:
    """oublie les sessions muettes (positions en mémoire au plus IDLE_S, même si personne n'ouvre la carte du staff)."""
    now = time.monotonic()
    with _lock:
        for sid in [k for k, v in _sessions.items() if now - v.seen > IDLE_S]:
            del _sessions[sid]


def ingest(steam_id: str, samples: list[dict]) -> dict:
    _sweep()
    sess = session(steam_id)
    with sess.lock:
        sess.seen = time.monotonic()
        srv = adapters.server_of(steam_id)
        sess.track.set_zones([z for z in zones() if z.params.get("_server") in (None, srv)])
        events: list[dict] = []
        for s in rebase(samples, time.monotonic(), sess.srv_t):
            s = dict(s, car=adapters.real_car(steam_id, adapters.car_key(s.get("car"))))
            events += sess.track.feed(s)
            sess.srv_t = s["t"]
        last = sess.track.last
        if last is None:
            return phone(steam_id)
        now = last["t"]
        sess.trail.append((time.monotonic(), last["x"], last["z"]))
        while sess.trail and time.monotonic() - sess.trail[0][0] > TRAIL_S:
            sess.trail.popleft()

        if time.monotonic() - sess.owned_at > 30:
            before, sess.owned, sess.owned_at = sess.owned, economy.owned_keys(steam_id), time.monotonic()
            car = sess.track.car
            if before and car in before and car not in sess.owned and economy.enforce_ownership():  # location finie ou voiture gagée, au volant
                economy.message(steam_id, "loan_overdue" if car in economy.pledged_keys(steam_id) else "rental_over")
        enforce = economy.enforce_ownership()
        zs = {z.id: z for z in sess.track.zones}
        effects = sess.rules.on_events(events, zs, sess.track.car, sess.owned, enforce, now)

        if not sess.loaded:
            sess.loaded = True
            # nouvelle session = retour après au moins IDLE_S sans données (serveur quitté) : le jeu ne remet pas la voiture
            # où elle était, la mission choisie ou en cours est donc annulée, sans amende (demande de Florian du 11/12/2026)
            left = RpMission.query.filter(RpMission.steam_id == steam_id, RpMission.state.in_(("accepted", "active"))).all()
            for row in left:
                row.state = "cancelled"
            if left:
                db.session.commit()
                economy.message(steam_id, "mission_left")
            for row in RpMission.query.filter(RpMission.steam_id == steam_id, RpMission.state.in_(OPEN)).order_by(RpMission.id).all():
                m = _mission_from_db(row, now)
                if m:
                    sess.missions.append(m)
        # un arrêt au départ charge toutes les offres acceptées de ce lieu (dans la limite) ; sans offre acceptée, la plus ancienne seulement
        stops = {e["zone"] for e in events if e["type"] == "stop"}
        chosen_here = {m.pickup.id for m in sess.missions if m.state == "accepted" and m.pickup.id in stops}
        started_here = set()
        for m in sorted(sess.missions, key=lambda x: (x.state != "accepted", x.id)):
            was = m.state
            wait = m.state == "offered" and (m.pickup.id in chosen_here or m.pickup.id in started_here)
            effects += m.on_events(events, now, can_start=None if wait else _can_start(sess, m), auto=sess.auto_missions)
            if was != "active" and m.state == "active":
                started_here.add(m.pickup.id)

        p = economy.player(steam_id)
        if p is not None and not p.frozen:
            for e in events:  # passeport Eifel : s'arrêter à un lieu donne un tampon
                if e["type"] == "stop" and zs.get(e["zone"]) is not None and zs[e["zone"]].kind == "landmark":
                    economy.stamp(steam_id, zs[e["zone"]])
        from . import police
        if any(e["type"] == "jump" for e in events):
            police.jumped(steam_id)
        police.tick(steam_id)
        if p is not None and p.frozen and sess.missions:
            for m in sess.missions:  # compte gelé par le staff : aucune mission ne va au bout
                for e in m.cancel():
                    _end_row(e["mission"], "cancelled")
        for eff in effects:
            _apply(sess, p, eff, now, enforce)
        _prune(sess, now)
        offered = sum(1 for m in sess.missions if m.state == "offered")
        if p and p.available and not p.frozen and p.points > 0 and offered < missions.MAX_OFFERS and now - sess.last_offer >= OFFER_EVERY_S:
            sess.last_offer = now
            _offer(sess, p, now)
        db.session.commit()
    return phone(steam_id)


OPEN = ("offered", "accepted", "active")


def _can_start(sess: Session, m: missions.Mission) -> bool:
    """une mission de plus est possible : au plus MAX_ACTIVE livraisons en même temps, une course de taxi toujours seule."""
    act = [x for x in sess.missions if x.state == "active" and x is not m]
    if not act:
        return True
    if m.kind == missions.HEAVY and any(x.kind == missions.HEAVY for x in act):
        return False   # un seul lest par voiture : un colis lourd à la fois
    return m.job != "taxi" and all(x.job != "taxi" for x in act) and len(act) < missions.MAX_ACTIVE


def _prune(sess: Session, now: float) -> None:
    """oublie les missions finies ; une offre en moins laisse souffler avant la suivante."""
    keep = [m for m in sess.missions if m.state in OPEN]
    if len(keep) != len(sess.missions):
        sess.missions = keep
        sess.last_offer = now


def _find(sess: Session, mission_id) -> missions.Mission | None:
    return next((m for m in sess.missions if m.id == mission_id), None)


def primary(sess: Session) -> missions.Mission | None:
    """mission guidée par le GPS : celle en cours qui presse le plus, sinon la choisie, sinon la première offre."""
    act = [m for m in sess.missions if m.state == "active"]
    if act:
        return min(act, key=lambda m: m.deadline_s - (time.monotonic() - m.started_at) if m.started_at is not None else 0)
    return next((m for m in sess.missions if m.state == "accepted"), None) or next((m for m in sess.missions if m.state == "offered"), None)


def choose(steam_id: str, mission_id: int, accept: bool) -> str:
    """le joueur accepte ou refuse une offre (ZCoach, page RP) ; 'ok' ou le code d'erreur."""
    sess = _sessions.get(steam_id)
    if sess is None:
        return "not_connected"
    with sess.lock:
        m = _find(sess, mission_id)
        if accept and m is not None and m.state == "offered" and sum(1 for x in sess.missions if x.state in ("accepted", "active")) >= missions.MAX_ACTIVE:
            return "full"   # déjà assez de missions choisies ou en cours
        if m is None or not (m.accept() if accept else m.refuse()):
            return "mission"
        row = db.session.get(RpMission, m.id)
        if row:
            row.state = m.state
            if not accept:
                row.ended_at = _utcnow()
        if accept:
            economy.message(steam_id, "mission_accepted", **{"from": m.pickup.name})
        _prune(sess, time.monotonic())
    return "ok"


def _apply(sess: Session, p: RpPlayer | None, eff: dict, now: float, enforce: bool) -> None:
    sid, kind = sess.steam_id, eff["kind"]
    if kind == "fine":
        f = economy.fine(sid, eff["reason"], eff["amount"], eff.get("points", 0),
                         detail=str(eff.get("params", {}).get("place") or eff.get("params", {}).get("car") or ""),
                         x=eff.get("x"), z=eff.get("z"))
        economy.message(sid, "fine_" + eff["reason"], amount=f.amount, **eff.get("params", {}))
    elif kind == "debit":
        note, amount, key = str(eff.get("params", {}).get("place") or ""), eff["amount"], "debit_" + eff["reason"]
        if eff["reason"] in ("repair", "tow") and economy.insured_until(sid):
            amount, covered = rules.insured_share(amount, economy.load_config())
            note, key = f"assurance −{covered}", key + "_insured"
            eff = dict(eff, params=dict(eff.get("params", {}), covered=covered))
        if amount:
            economy.post(sid, -amount, eff["reason"], note=note)
        economy.message(sid, key, amount=amount, **eff.get("params", {}))
    elif kind == "message":
        economy.message(sid, eff["key"], spoken=eff.get("spoken", True), **eff.get("params", {}))
    elif kind == "cancel_missions":
        for m in sess.missions:   # saut ou remise à neuf : les missions en cours s'arrêtent, les offres restent
            if m.state == "active":
                for e in m.cancel():
                    _end_row(e["mission"], "cancelled")
                    economy.message(sid, "mission_cancel_" + eff["reason"])
    elif kind == "mission_busy":
        economy.message(sid, "mission_busy", spoken=False)
    elif kind == "mission_started":
        row = db.session.get(RpMission, eff["mission"])
        if row:
            row.state = "active"
            m = _find(sess, eff["mission"])
            if row.kind == missions.HEAVY and not _ballast(sid, True):
                # lest refusé (voiture introuvable, console coupée) : livraison normale, prime normale
                cfg = economy.load_config()
                row.kind = m.kind = "delivery"
                row.reward = m.reward = round(row.reward * 100 / (100 + int(cfg["cargo_bonus_pct"])))
                economy.message(sid, "mission_heavy_off")
            key = "mission_start_" + row.kind
            economy.message(sid, key, to=m.dropoff.name, minutes=max(1, round(m.deadline_s / 60)),
                            kg=min(100, int(economy.load_config()["cargo_ballast_kg"])))
    elif kind == "mission_done":
        row = db.session.get(RpMission, eff["mission"])
        if not sess.rules.owned_ok(sess.track.car, sess.owned, enforce):
            got = 0
            economy.message(sid, "unowned_warn", car=sess.track.car)
        elif p is not None and p.frozen:
            got = 0
        else:
            got = economy.room_to_earn(sid, eff["amount"], sess.rules.cfg["earn_cap_hour"])
        if row:
            m = _find(sess, eff["mission"])
            row.paid, row.shocks, row.harsh = got, m.shocks if m else 0, m.harsh if m else 0
            _end_row(row.id, "done")
        if got:
            economy.post(sid, got, "mission", ref=f"mission #{eff['mission']}")
            if p:
                p.xp = (p.xp or 0) + max(1, got // 10)
            economy.message(sid, "mission_done", amount=got)
            taken = economy.loan_share(sid, got)
            if taken:
                economy.message(sid, "loan_taken", amount=taken, left=economy.open_loan(sid).due if economy.open_loan(sid) else 0)
        elif eff["amount"]:
            economy.message(sid, "mission_capped")
    elif kind == "mission_failed":
        _end_row(eff["mission"], "failed")
        economy.message(sid, "mission_late")
    elif kind == "mission_expired":
        _end_row(eff["mission"], "expired")


def _end_row(mission_id: int, state: str) -> None:
    row = db.session.get(RpMission, mission_id)
    if row:
        if row.kind == missions.HEAVY and row.state == "active":
            _ballast(row.steam_id, False)  # colis livré, perdu ou annulé : lest retiré
        row.state, row.ended_at = state, _utcnow()


def _ballast(steam_id: str, on: bool) -> bool:
    """pose ou retire le lest du colis lourd. Retrait : 0 si la commande fixe le lest, −kg si elle l'ajoute (réglage cargo_ballast_add)."""
    cfg = economy.load_config()
    kg = min(100, int(cfg["cargo_ballast_kg"]))
    if on:
        return adapters.set_ballast(steam_id, kg)
    return adapters.set_ballast(steam_id, -kg if int(cfg["cargo_ballast_add"]) else 0)


def _offer(sess: Session, p: RpPlayer, now: float) -> None:
    planned = None
    for kind in random.sample(missions.KINDS, len(missions.KINDS)):  # un métier sans zones possibles laisse sa place à l'autre
        planned = missions.plan(kind, sess.track.zones)
        if planned:
            break
    if planned is None:
        return
    a, b, reward, deadline = planned
    cfg = economy.load_config()
    reward = round(reward * cfg["mission_pct"] / 100)
    kg = min(100, int(cfg["cargo_ballast_kg"]))
    if kind == "delivery" and kg > 0 and random.random() * 100 < int(cfg["cargo_share_pct"]) \
            and adapters.car_number(sess.steam_id) is not None:
        kind, reward = missions.HEAVY, reward * (100 + int(cfg["cargo_bonus_pct"])) // 100
    row = RpMission(steam_id=sess.steam_id, kind=kind, pickup_id=a.id, dropoff_id=b.id, reward=reward, deadline_s=deadline)
    db.session.add(row)
    db.session.flush()
    sess.missions.append(missions.Mission(row.id, kind, a, b, reward, deadline, offered_at=now))
    economy.message(sess.steam_id, "mission_offer_" + kind, **{"from": a.name, "to": b.name, "reward": reward, "kg": kg})


def phone(steam_id: str) -> dict:
    """état du téléphone RP renvoyé à l'agent ; les messages rendus sont marqués comme distribués."""
    from .models import RpFine
    p = economy.player(steam_id)
    msgs = (RpMessage.query.filter_by(steam_id=steam_id, delivered_at=None)
            .order_by(RpMessage.id).limit(10).all())
    for m in msgs:
        m.delivered_at = _utcnow()
    unpaid = RpFine.query.filter_by(steam_id=steam_id, state="unpaid").all()
    sess = _sessions.get(steam_id)
    def view(m):
        d = dict(id=m.id, kind=m.job, heavy=m.kind == missions.HEAVY, state=m.state, pickup=m.pickup.name, dropoff=m.dropoff.name, reward=m.reward,
                 pickup_xz=[m.pickup.x, m.pickup.z], dropoff_xz=[m.dropoff.x, m.dropoff.z])
        if m.state == "active" and sess.track.last:
            d["remaining_s"] = max(0, round(m.deadline_s - (sess.track.last["t"] - m.started_at)))
        return d
    # « mission » : celle que le GPS guide (comme avant) ; « missions » : toutes, pour accepter ou refuser les offres
    pm = primary(sess) if sess else None
    mission = view(pm) if pm else None
    all_missions = [view(m) for m in sess.missions] if sess else []
    from . import police
    from .models import RpStamp
    chase = police.chase_of(steam_id)
    if chase:
        other = chase["target"] if chase["role"] == "officer" else chase["officer"]
        op = economy.player(other)
        d = police.distance(steam_id, other)
        chase = dict(role=chase["role"], other=op.name if op else "?", dist=round(d) if d is not None else None)
    stamps = dict(count=RpStamp.query.filter_by(steam_id=steam_id).count(),
                  total=RpZone.query.filter_by(kind="landmark", enabled=True).count())
    db.session.commit()
    return dict(
        ok=True,
        chase=chase,
        stamps=stamps,
        currency=economy.currency(),
        balance=p.balance if p else 0,
        points=p.points if p else 0,
        available=bool(p and p.available),
        fines=dict(count=len(unpaid), total=sum(f.amount for f in unpaid)),
        mission=mission,
        missions=all_missions,
        messages=[dict(id=m.id, text=m.text, spoken=m.spoken) for m in msgs],
    )


def live_players() -> list[dict]:
    """joueurs RP vus récemment (carte du staff) ; les sessions inactives sont oubliées ici."""
    out, now = [], time.monotonic()
    with _lock:
        for sid, s in list(_sessions.items()):
            if now - s.seen > IDLE_S:
                del _sessions[sid]
                continue
            if s.track.last:
                out.append(dict(steam_id=sid, x=s.track.last["x"], z=s.track.last["z"], speed=round(s.track.last["speed"]),
                                car=s.track.car, trail=[[round(x, 1), round(z, 1)] for _, x, z in s.trail],
                                mission=(primary(s).kind if primary(s) else None), source="zcoach"))
    # joueurs sans ZCoach : position connue du bot (direct UDP, ou carte du monde du freeroam depuis le serveur
    # 0.10.2, qui donne toute la carte mais sans la vitesse — d'où speed à None) ; ZCoach reste prioritaire.
    from app.services import ace_tcp_client
    have = {o["steam_id"] for o in out}
    for b in ace_tcp_client.car_positions():
        if b["steam_id"] and b["steam_id"] in have:
            continue
        have.add(b["steam_id"])
        out.append(dict(steam_id=b["steam_id"], x=b["x"], z=b["z"],
                        speed=round(b["speed"]) if b["speed"] is not None else None, car=None,
                        trail=b["trail"], mission=None, source="bot", name=b["name"]))
    ids = [o["steam_id"] for o in out if o["steam_id"]]
    names = {p.steam_id: p.name for p in RpPlayer.query.filter(RpPlayer.steam_id.in_(ids)).all()} if ids else {}
    for o in out:
        o["name"] = names.get(o["steam_id"]) or o.get("name") or "?"
    return out
