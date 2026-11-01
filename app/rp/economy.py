"""Argent RP en base : grand livre, amendes, achats, virements, messages. Appelé dans un contexte d'application Flask.

Le solde est mis à jour par une seule requête UPDATE (balance = balance + montant) : deux envois simultanés ne s'écrasent pas.
Les débits imposés (carburant, amendes, réparations) peuvent rendre le solde négatif (dette) ; les dépenses choisies
(achat, virement, paiement d'amende) exigent un solde suffisant.
"""

from __future__ import annotations

import json
import os

from sqlalchemy import func, update

from app.services.database import db

from . import rules, texts
from .models import (RpCar, RpFine, RpMessage, RpOwnership, RpPlayer, RpTransaction, _utcnow)

CONFIG_KEY = "rp_config"


def currency() -> str:
    return (os.environ.get("RP_CURRENCY") or "cr").strip()[:8]


def load_config() -> dict:
    """barèmes du propriétaire (page Réglages RP), complétés par les valeurs par défaut."""
    from app.services import panel_state
    try:
        raw = json.loads(panel_state.get(CONFIG_KEY) or "{}")
    except (ValueError, TypeError):
        raw = {}
    return rules.config(raw)


def _valid_value(k, v) -> bool:
    if k == "speeding":
        return (isinstance(v, list) and 0 < len(v) <= 10 and
                all(isinstance(r, list) and len(r) == 3 and all(isinstance(x, (int, float)) and 0 <= x <= 1e6 for x in r) for r in v))
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1e7


def save_config(values: dict) -> dict:
    """fusionne avec les barèmes en place : un réglage envoyé seul ne remet pas les autres à zéro ; valeur invalide ignorée."""
    from app.services import panel_state
    cfg = rules.config({**load_config(), **{k: v for k, v in values.items() if k in rules.DEFAULTS and _valid_value(k, v)}})
    cfg["speeding"] = sorted(cfg["speeding"], key=lambda r: r[0])
    panel_state.set(CONFIG_KEY, json.dumps({k: cfg[k] for k in rules.DEFAULTS}))
    return cfg


def player(steam_id: str, name: str | None = None, create: bool = False) -> RpPlayer | None:
    p = db.session.get(RpPlayer, steam_id)
    if p is None and create:
        p = RpPlayer(steam_id=steam_id, name=(name or steam_id)[:50], points=int(load_config()["licence_points"]))
        db.session.add(p)
        db.session.flush()
    return p


def post(steam_id: str, amount: int, kind: str, ref: str | None = None, note: str | None = None,
         actor: str = "système") -> RpTransaction:
    """écrit un mouvement et met le solde à jour (dans la transaction en cours : l'appelant fait commit)."""
    tx = RpTransaction(steam_id=steam_id, amount=int(amount), kind=kind, ref=ref, note=(note or "")[:200] or None, actor=actor)
    db.session.add(tx)
    db.session.execute(update(RpPlayer).where(RpPlayer.steam_id == steam_id)
                       .values(balance=RpPlayer.balance + int(amount)))
    return tx


def spend(steam_id: str, amount: int, kind: str, ref: str | None = None, note: str | None = None,
          actor: str = "système") -> bool:
    """dépense choisie : refusée (False) si le solde ne suffit pas. Le contrôle et le débit tiennent en une requête."""
    amount = int(amount)
    if amount <= 0:
        return False
    res = db.session.execute(update(RpPlayer)
                             .where(RpPlayer.steam_id == steam_id, RpPlayer.balance >= amount)
                             .values(balance=RpPlayer.balance - amount))
    if res.rowcount != 1:
        return False
    db.session.add(RpTransaction(steam_id=steam_id, amount=-amount, kind=kind, ref=ref, note=note, actor=actor))
    return True


DM_KEYS = ("fine_", "payment_in", "licence_suspended")  # ce qui mérite aussi un message privé Discord


def message(steam_id: str, key: str, spoken: bool = True, **params) -> RpMessage:
    p = db.session.get(RpPlayer, steam_id)
    lang = (p.lang if p else None) or "fr"
    m = RpMessage(steam_id=steam_id, text=texts.render(key, lang, cur=currency(), **params)[:300], spoken=spoken)
    db.session.add(m)
    if p is not None and p.discord_id and key.startswith(DM_KEYS):
        from . import discord_bot
        discord_bot.dm_async(p.discord_id, m.text)
    return m


def fine(steam_id: str, reason: str, amount: int, points: int = 0, detail: str = "", x=None, z=None,
         issuer: str = "radar") -> RpFine:
    """amende à payer (pas débitée d'office) ; les points sont retirés tout de suite."""
    f = RpFine(steam_id=steam_id, reason=reason, amount=int(amount), points=int(points), detail=detail[:200],
               x=x, z=z, issuer=issuer)
    db.session.add(f)
    if points:
        before = db.session.get(RpPlayer, steam_id)
        had = before.points if before else 0
        db.session.execute(update(RpPlayer).where(RpPlayer.steam_id == steam_id)
                           .values(points=func.max(RpPlayer.points - int(points), 0)))
        db.session.flush()
        if before is not None:
            db.session.refresh(before)
            if had > 0 and before.points == 0:
                message(steam_id, "licence_suspended")
    db.session.flush()
    return f


def pay_fine(steam_id: str, fine_id: int) -> str:
    """'ok', 'not_found' ou 'balance'."""
    f = db.session.get(RpFine, fine_id)
    if f is None or f.steam_id != steam_id or f.state != "unpaid":
        return "not_found"
    if not spend(steam_id, f.amount, "fine", ref=f"amende #{f.id}"):
        return "balance"
    f.state = "paid"
    return "ok"


def cancel_fine(fine_id: int, actor: str) -> bool:
    """annulation par le staff : rend les points, rembourse si elle était payée."""
    f = db.session.get(RpFine, fine_id)
    if f is None or f.state == "cancelled":
        return False
    if f.state == "paid":
        post(f.steam_id, f.amount, "refund", ref=f"amende #{f.id}", actor=actor)
    if f.points:
        db.session.execute(update(RpPlayer).where(RpPlayer.steam_id == f.steam_id)
                           .values(points=RpPlayer.points + f.points))
    f.state = "cancelled"
    return True


def transfer(src: str, dst: str, amount: int, note: str = "") -> str:
    """virement entre joueurs : 'ok', 'self', 'amount', 'unknown', 'balance'."""
    if src == dst:
        return "self"
    if int(amount) <= 0:
        return "amount"
    target = db.session.get(RpPlayer, dst)
    if target is None or not target.consented():
        return "unknown"
    if not spend(src, amount, "transfer", ref=dst, note=note, actor=src):
        return "balance"
    post(dst, amount, "transfer", ref=src, note=note, actor=src)
    sender = db.session.get(RpPlayer, src)
    message(dst, "payment_in", who=sender.name if sender else src, amount=int(amount))
    return "ok"


def buy_car(steam_id: str, car_id: int) -> str:
    """achat à la concession : 'ok', 'unknown', 'owned', 'balance'."""
    car = db.session.get(RpCar, car_id)
    if car is None or not car.on_sale:
        return "unknown"
    if RpOwnership.query.filter_by(steam_id=steam_id, car_id=car_id).first():
        return "owned"
    if car.price and not spend(steam_id, car.price, "purchase", ref=car.key, note=car.label):
        return "balance"
    db.session.add(RpOwnership(steam_id=steam_id, car_id=car_id, paid=car.price))
    return "ok"


def owned_keys(steam_id: str) -> set[str]:
    rows = (db.session.query(RpCar.key).join(RpOwnership, RpOwnership.car_id == RpCar.id)
            .filter(RpOwnership.steam_id == steam_id).all())
    return {k for (k,) in rows}


def enforce_ownership() -> bool:
    """le contrôle de la voiture conduite n'a de sens que si la concession vend au moins une voiture."""
    return db.session.query(RpCar.id).filter_by(on_sale=True).first() is not None


def delete_player(steam_id: str) -> None:
    """droit à l'effacement : toutes les lignes du joueur disparaissent (le grand livre compris)."""
    from .models import RpDevice, RpMission
    for model in (RpMessage, RpFine, RpMission, RpOwnership, RpTransaction, RpDevice):
        model.query.filter_by(steam_id=steam_id).delete()
    p = db.session.get(RpPlayer, steam_id)
    if p:
        db.session.delete(p)


def export_player(steam_id: str) -> dict:
    """droit d'accès : tout ce que le serveur garde sur le joueur."""
    from .models import RpDevice, RpMission

    def rows(model, *cols):
        return [{c: (getattr(r, c).isoformat() if hasattr(getattr(r, c), "isoformat") else getattr(r, c)) for c in cols}
                for r in model.query.filter_by(steam_id=steam_id).all()]
    p = db.session.get(RpPlayer, steam_id)
    return {
        "exported_at": _utcnow().isoformat(),
        "player": None if p is None else {c: getattr(p, c) if not hasattr(getattr(p, c), "isoformat") else getattr(p, c).isoformat()
                                          for c in ("steam_id", "name", "lang", "consent_version", "consent_at", "balance",
                                                    "xp", "points", "frozen", "discord_id", "created_at")},
        "devices": rows(RpDevice, "id", "label", "created_at", "last_seen", "revoked"),
        "transactions": rows(RpTransaction, "id", "amount", "kind", "ref", "note", "actor", "created_at"),
        "fines": rows(RpFine, "id", "reason", "amount", "points", "detail", "x", "z", "state", "issuer", "created_at"),
        "missions": rows(RpMission, "id", "kind", "reward", "state", "paid", "created_at", "ended_at"),
        "cars": rows(RpOwnership, "car_id", "bought_at", "paid"),
        "messages": rows(RpMessage, "id", "text", "created_at", "delivered_at"),
    }
