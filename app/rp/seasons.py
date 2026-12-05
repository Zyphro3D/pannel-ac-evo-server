"""Saisons RP : classement sur l'argent gagné pendant la saison (missions et primes du passeport), primes du podium à la clôture,
permis rendu à tous au début de la saison suivante (réglable). Les soldes ne sont jamais remis à zéro (crédits en cours).

La clôture se fait à la première requête qui voit la saison échue (pas de tâche de fond) ; le UPDATE conditionnel sur ended_at
garantit qu'une seule requête la clôt quand deux arrivent ensemble.
"""

from __future__ import annotations

import json
import time
from datetime import timedelta

from sqlalchemy import func, update

from app.services.database import db

from . import economy
from .models import RpPlayer, RpSeason, RpTransaction, _utcnow

SCORED = ("mission", "stamp")
_checked = 0.0


def current() -> RpSeason:
    """saison en cours (créée au premier appel)."""
    s = RpSeason.query.filter(RpSeason.ended_at.is_(None)).order_by(RpSeason.id.desc()).first()
    if s is None:
        s = RpSeason(started_at=_utcnow())
        db.session.add(s)
        db.session.flush()
    return s


def ends_at(s: RpSeason, cfg: dict):
    days = min(int(cfg["season_days"]), 366)
    return s.started_at + timedelta(days=days) if days > 0 else None


def ranking(s: RpSeason, limit: int | None = None) -> list[dict]:
    """[{steam_id, name, score}] du meilleur au moins bon ; comptes gelés exclus."""
    q = (db.session.query(RpTransaction.steam_id, RpPlayer.name, func.sum(RpTransaction.amount).label("score"))
         .join(RpPlayer, RpPlayer.steam_id == RpTransaction.steam_id)
         .filter(RpTransaction.kind.in_(SCORED), RpTransaction.amount > 0, RpTransaction.created_at >= s.started_at,
                 RpPlayer.frozen.is_(False))
         .group_by(RpTransaction.steam_id, RpPlayer.name)
         .order_by(func.sum(RpTransaction.amount).desc(), RpTransaction.steam_id))
    if s.ended_at is not None:
        q = q.filter(RpTransaction.created_at < s.ended_at)
    rows = q.limit(limit).all() if limit else q.all()
    return [dict(steam_id=r[0], name=r[1], score=int(r[2])) for r in rows]


def close(s: RpSeason, actor: str = "système") -> bool:
    """clôt la saison : primes du podium, résultats gardés, permis rendus, saison suivante ouverte. False si déjà close."""
    now = _utcnow()
    res = db.session.execute(update(RpSeason).where(RpSeason.id == s.id, RpSeason.ended_at.is_(None)).values(ended_at=now))
    if res.rowcount != 1:
        return False
    db.session.refresh(s)
    cfg = economy.load_config()
    prizes = [int(cfg["season_prize_1"]), int(cfg["season_prize_2"]), int(cfg["season_prize_3"])]
    podium = []
    for i, r in enumerate(ranking(s, 3)):
        prize = prizes[i]
        if prize > 0:
            economy.post(r["steam_id"], prize, "season", ref=f"saison {s.id}", note=f"place {i + 1}", actor=actor)
        economy.message(r["steam_id"], "season_prize", rank=i + 1, season=s.id, amount=prize)
        podium.append(dict(rank=i + 1, name=r["name"], score=r["score"], prize=prize))
    s.results = json.dumps(podium, ensure_ascii=False)
    if int(cfg["season_reset_points"]):
        db.session.execute(update(RpPlayer).values(points=int(cfg["licence_points"])))
    db.session.add(RpSeason(started_at=now))
    return True


def tick(force: bool = False) -> None:
    """à appeler sur les requêtes : clôt la saison échue (vérifié au plus une fois par minute et par processus)."""
    global _checked
    if not force and time.monotonic() - _checked < 60:
        return
    _checked = time.monotonic()
    cfg = economy.load_config()
    s = current()
    end = ends_at(s, cfg)
    if end is not None and _utcnow() >= end:
        close(s)
    db.session.commit()


def summary(sid: str | None = None) -> dict | None:
    """saison en cours pour les pages : numéro, fin, top 10, place du joueur ; None si les saisons sont coupées."""
    cfg = economy.load_config()
    s = current()
    end = ends_at(s, cfg)
    if end is None:
        return None
    rank = ranking(s)
    me = next(((i + 1, r["score"]) for i, r in enumerate(rank) if r["steam_id"] == sid), None)
    last = RpSeason.query.filter(RpSeason.ended_at.isnot(None)).order_by(RpSeason.id.desc()).first()
    return dict(number=s.id, started=s.started_at.isoformat(), ends=end.isoformat(),
                top=[dict(rank=i + 1, name=r["name"], score=r["score"]) for i, r in enumerate(rank[:10])],
                me=dict(rank=me[0], score=me[1]) if me else None, players=len(rank),
                prizes=[int(cfg["season_prize_1"]), int(cfg["season_prize_2"]), int(cfg["season_prize_3"])],
                last=dict(number=last.id, podium=json.loads(last.results or "[]")) if last else None)
