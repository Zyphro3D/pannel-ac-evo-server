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
from .models import (RpCar, RpFine, RpMessage, RpOwnership, RpPlayer, RpTransaction, _utcnow, token_hash)

CONFIG_KEY = "rp_config"


CURRENCY_KEY = "rp_currency"


def currency() -> str:
    """nom de la monnaie : réglé dans l'onglet Barèmes, sinon RP_CURRENCY, sinon « cr »."""
    from app.services import panel_state
    return panel_state.get(CURRENCY_KEY) or (os.environ.get("RP_CURRENCY") or "cr").strip()[:8]


def save_currency(value) -> str:
    """vide = retour à RP_CURRENCY ou « cr » ; valeur refusée (pas du texte, trop longue, caractères de balisage) = inchangée."""
    from app.services import panel_state
    if isinstance(value, str):
        v = " ".join(value.split())
        if len(v) <= 8 and v.isprintable() and not any(c in v for c in "<>&\"'`{}"):
            panel_state.set(CURRENCY_KEY, v)
    return currency()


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
    top = 100 if k in ("insurance_cover_pct", "rental_pct", "credit_down_pct", "credit_share_pct", "cargo_ballast_kg",
                                 "cargo_share_pct") else 1e7
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= top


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
        from .models import RpTombstone
        points = int(load_config()["licence_points"])
        tomb = db.session.get(RpTombstone, token_hash("rp:" + steam_id))
        p = RpPlayer(steam_id=steam_id, name=(name or "Pilote")[:50], points=min(points, tomb.points) if tomb else points,
                     balance=min(0, tomb.balance) if tomb else 0, frozen=bool(tomb and tomb.frozen))
        db.session.add(p)
        db.session.flush()
        budget = int(load_config()["start_budget"])
        if budget > 0:
            post(steam_id, budget, "start")
    return p


def transferable(steam_id: str) -> int:
    """ce que le joueur peut donner : l'argent gagné ou reçu, jamais le budget de départ (sinon on recrée des comptes pour le verser à un ami)."""
    from sqlalchemy import func as f
    p = db.session.get(RpPlayer, steam_id)
    start = db.session.query(f.coalesce(f.sum(RpTransaction.amount), 0)).filter_by(steam_id=steam_id, kind="start").scalar()
    if not start:
        return p.balance if p else 0
    net = db.session.query(f.coalesce(f.sum(RpTransaction.amount), 0)).filter(
        RpTransaction.steam_id == steam_id,
        (RpTransaction.kind == "transfer") | (RpTransaction.kind.in_(("mission", "stamp", "season", "staff")))).scalar()
    return max(0, int(net or 0))


def room_to_earn(steam_id: str, amount: int, cap: int) -> int:
    """part d'un gain de mission permise par le plafond horaire, comptée EN BASE sur la dernière heure réelle
    (ni un redémarrage du panneau ni une session oubliée ne remettent le compteur à zéro)."""
    from datetime import timedelta
    from sqlalchemy import func as f
    since = _utcnow() - timedelta(hours=1)
    got = db.session.query(f.coalesce(f.sum(RpTransaction.amount), 0)).filter(
        RpTransaction.steam_id == steam_id, RpTransaction.kind == "mission", RpTransaction.created_at >= since).scalar()
    return max(0, min(int(amount), int(cap) - int(got or 0)))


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
    cond = [RpPlayer.steam_id == steam_id, RpPlayer.balance >= amount]
    if kind != "fine":
        cond.append(RpPlayer.frozen.is_(False))  # compte gelé : il peut seulement payer ses amendes
    res = db.session.execute(update(RpPlayer).where(*cond).values(balance=RpPlayer.balance - amount))
    if res.rowcount != 1:
        return False
    db.session.add(RpTransaction(steam_id=steam_id, amount=-amount, kind=kind, ref=ref, note=note, actor=actor))
    return True


DM_KEYS = ("fine_", "payment_in", "licence_suspended", "season_")  # ce qui mérite aussi un message privé Discord


def message(steam_id: str, key: str, spoken: bool = True, **params) -> RpMessage:
    p = db.session.get(RpPlayer, steam_id)
    lang = (p.lang if p else None) or "fr"
    m = RpMessage(steam_id=steam_id, text=texts.render(key, lang, cur=currency(), **params)[:300], spoken=spoken)
    db.session.add(m)
    if p is not None and p.discord_id and key.startswith(DM_KEYS):
        from . import discord_bot
        discord_bot.dm_async(p.discord_id, discord_bot.md_escape(m.text))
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
            f.points = had - before.points  # points VRAIMENT retirés : une annulation ne rend jamais plus
            if had > 0 and before.points == 0:
                message(steam_id, "licence_suspended")
    db.session.flush()
    return f


def pay_fine(steam_id: str, fine_id: int) -> str:
    """'ok', 'not_found' ou 'balance'."""
    f = db.session.get(RpFine, fine_id)
    if f is None or f.steam_id != steam_id:
        return "not_found"
    # réserve l'amende d'abord (une seule requête gagne), débite ensuite : deux clics simultanés ne paient pas deux fois
    res = db.session.execute(update(RpFine).where(RpFine.id == fine_id, RpFine.state == "unpaid").values(state="paid"))
    if res.rowcount != 1:
        return "not_found"
    if not spend(steam_id, f.amount, "fine", ref=f"amende #{f.id}"):
        db.session.execute(update(RpFine).where(RpFine.id == fine_id).values(state="unpaid"))
        return "balance"
    db.session.refresh(f)
    return "ok"


def cancel_fine(fine_id: int, actor: str) -> bool:
    """annulation par le staff : rend les points, rembourse si elle était payée."""
    f = db.session.get(RpFine, fine_id)
    if f is None or f.state == "cancelled":
        return False
    if f.state == "paid":
        post(f.steam_id, f.amount, "refund", ref=f"amende #{f.id}", actor=actor)
    if f.points:
        cap = int(load_config()["licence_points"])
        db.session.execute(update(RpPlayer).where(RpPlayer.steam_id == f.steam_id)
                           .values(points=func.min(RpPlayer.points + f.points, cap)))
    f.state = "cancelled"
    return True


def transfer(src: str, dst: str, amount: int, note: str = "") -> str:
    """virement entre joueurs : 'ok', 'self', 'amount', 'unknown', 'balance'."""
    if src == dst:
        return "self"
    if not 0 < int(amount) <= 10**9:
        return "amount"
    target = db.session.get(RpPlayer, dst)
    if target is None or not target.consented():
        return "unknown"
    sender0 = db.session.get(RpPlayer, src)
    if target.frozen or (sender0 is not None and sender0.frozen):
        return "frozen"  # rien n'entre sur un compte gelé (sinon on vide un compte gelé vers un second compte, et inversement)
    if int(amount) > transferable(src):
        return "balance"
    if not spend(src, amount, "transfer", ref=target.name, note=note, actor="joueur"):  # jamais le Steam ID de l'autre
        return "balance"
    sender = db.session.get(RpPlayer, src)
    post(dst, amount, "transfer", ref=sender.name if sender else "?", note=note, actor="joueur")
    message(dst, "payment_in", who=sender.name if sender else src, amount=int(amount))
    return "ok"


def buy_car(steam_id: str, car_id: int) -> str:
    """achat à la concession : 'ok', 'unknown', 'owned', 'balance'."""
    car = db.session.get(RpCar, car_id)
    if car is None or not car.on_sale:
        return "unknown"
    if RpOwnership.query.filter_by(steam_id=steam_id, car_id=car_id).first():
        return "owned"
    me = db.session.get(RpPlayer, steam_id)
    if me is not None and me.frozen:
        return "frozen"
    if car.price and not spend(steam_id, car.price, "purchase", ref=car.key, note=car.label):
        return "balance"
    db.session.add(RpOwnership(steam_id=steam_id, car_id=car_id, paid=car.price))
    return "ok"


def insured_until(steam_id: str):
    """fin de l'assurance du joueur si elle court encore, sinon None."""
    from .models import RpInsurance
    row = db.session.get(RpInsurance, steam_id)
    return row.until if row and row.until > _utcnow() else None


def buy_insurance(steam_id: str) -> str:
    """souscrire ou prolonger : 'ok', 'off' (prime à 0 sur ce serveur), 'frozen', 'balance'. Prolonge depuis la fin en cours."""
    from datetime import timedelta
    from .models import RpInsurance
    cfg = load_config()
    premium, days = int(cfg["insurance_premium"]), min(int(cfg["insurance_days"]), 365)
    if premium <= 0 or days <= 0:
        return "off"
    me = db.session.get(RpPlayer, steam_id)
    if me is not None and me.frozen:
        return "frozen"
    if not spend(steam_id, premium, "insurance", note=f"{days} j"):
        return "balance"
    row = db.session.get(RpInsurance, steam_id)
    start = max(row.until, _utcnow()) if row else _utcnow()
    if row is None:
        row = RpInsurance(steam_id=steam_id, until=start)
        db.session.add(row)
    row.until = start + timedelta(days=days)
    return "ok"


def credit_terms(car: RpCar, cfg: dict) -> dict | None:
    """apport et total à rembourser pour acheter « car » à crédit ; None si pas de crédit (coupé ou voiture gratuite)."""
    days = min(int(cfg["credit_days"]), 365)
    if days <= 0 or not car.price:
        return None
    down = -(-car.price * max(0, min(100, int(cfg["credit_down_pct"]))) // 100)   # arrondi au-dessus
    if down >= car.price:
        return None
    return dict(down=down, total=(car.price - down) * (100 + int(cfg["credit_rate_pct"])) // 100, days=days)


def open_loan(steam_id: str):
    from .models import RpLoan
    return RpLoan.query.filter(RpLoan.steam_id == steam_id, RpLoan.due > 0).first()


def buy_car_credit(steam_id: str, car_id: int) -> str:
    """achat à crédit : 'ok', 'unknown', 'off', 'owned', 'frozen', 'loan_open' (un seul crédit à la fois), 'balance' (apport)."""
    from datetime import timedelta
    from .models import RpLoan
    car = db.session.get(RpCar, car_id)
    if car is None or not car.on_sale:
        return "unknown"
    terms = credit_terms(car, load_config())
    if terms is None:
        return "off"
    if RpOwnership.query.filter_by(steam_id=steam_id, car_id=car_id).first():
        return "owned"
    me = db.session.get(RpPlayer, steam_id)
    if me is not None and me.frozen:
        return "frozen"
    if open_loan(steam_id):
        return "loan_open"
    if not spend(steam_id, terms["down"], "purchase", ref=car.key, note=f"{car.label} · apport"):
        return "balance"
    db.session.add(RpOwnership(steam_id=steam_id, car_id=car_id, paid=terms["down"]))
    db.session.add(RpLoan(steam_id=steam_id, car_id=car_id, total=terms["total"], due=terms["total"],
                          deadline=_utcnow() + timedelta(days=terms["days"])))
    return "ok"


def _repaid(loan, amount: int) -> None:
    loan.due -= amount
    if loan.due <= 0:
        loan.due = 0
        message(loan.steam_id, "loan_paid")


def repay_loan(steam_id: str, amount: int | None = None) -> str:
    """remboursement à la main (tout le reste si amount est vide) : 'ok', 'none', 'amount', 'balance'."""
    loan = open_loan(steam_id)
    if loan is None:
        return "none"
    amount = loan.due if amount is None else int(amount)
    if amount <= 0:
        return "amount"
    amount = min(amount, loan.due)
    if not spend(steam_id, amount, "loan", ref=f"crédit #{loan.id}"):
        return "balance"
    _repaid(loan, amount)
    return "ok"


def loan_share(steam_id: str, earned: int) -> int:
    """prélèvement sur un gain de mission tant qu'un crédit court ; renvoie le montant prélevé."""
    loan = open_loan(steam_id)
    if loan is None or earned <= 0:
        return 0
    take = min(loan.due, earned * max(0, min(100, int(load_config()["credit_share_pct"]))) // 100)
    if take:
        post(steam_id, -take, "loan", ref=f"crédit #{loan.id}", note="prélèvement mission")
        _repaid(loan, take)
    return take


def pledged_keys(steam_id: str) -> set[str]:
    """voitures gagées : crédit non soldé après l'échéance."""
    from .models import RpLoan
    rows = (db.session.query(RpCar.key).join(RpLoan, RpLoan.car_id == RpCar.id)
            .filter(RpLoan.steam_id == steam_id, RpLoan.due > 0, RpLoan.deadline < _utcnow()).all())
    return {k for (k,) in rows}


def rental_price(car: RpCar, cfg: dict) -> int:
    """prix d'une location : pourcentage du prix de vente, au moins 1 si la voiture est payante."""
    pct = max(0, min(100, int(cfg["rental_pct"])))
    return max(1, car.price * pct // 100) if car.price and pct else 0


def rent_car(steam_id: str, car_id: int) -> str:
    """location : 'ok', 'off' (location coupée ou voiture gratuite), 'unknown', 'owned', 'frozen', 'balance'.
    Relouer une voiture déjà louée prolonge depuis la fin en cours."""
    from datetime import timedelta
    from .models import RpRental
    cfg = load_config()
    car = db.session.get(RpCar, car_id)
    if car is None or not car.on_sale:
        return "unknown"
    hours, price = min(int(cfg["rental_hours"]), 24 * 30), rental_price(car, cfg)
    if not price or hours <= 0:
        return "off"
    if RpOwnership.query.filter_by(steam_id=steam_id, car_id=car_id).first():
        return "owned"
    me = db.session.get(RpPlayer, steam_id)
    if me is not None and me.frozen:
        return "frozen"
    if not spend(steam_id, price, "rental", ref=car.key, note=f"{car.label} · {hours} h"):
        return "balance"
    row = RpRental.query.filter_by(steam_id=steam_id, car_id=car_id).first()
    now = _utcnow()
    if row is None:
        row = RpRental(steam_id=steam_id, car_id=car_id, until=now)
        db.session.add(row)
    row.until = max(row.until, now) + timedelta(hours=hours)
    return "ok"


def rentals(steam_id: str) -> dict[int, object]:
    """locations en cours : car_id → fin."""
    from .models import RpRental
    return {r.car_id: r.until for r in RpRental.query.filter(RpRental.steam_id == steam_id, RpRental.until > _utcnow())}


def owned_keys(steam_id: str) -> set[str]:
    """voitures achetées et voitures louées dont la location court encore, moins les voitures gagées (crédit en retard)."""
    from .models import RpRental
    rows = (db.session.query(RpCar.key).join(RpOwnership, RpOwnership.car_id == RpCar.id)
            .filter(RpOwnership.steam_id == steam_id).all())
    rented = (db.session.query(RpCar.key).join(RpRental, RpRental.car_id == RpCar.id)
              .filter(RpRental.steam_id == steam_id, RpRental.until > _utcnow()).all())
    return {k for (k,) in rows + rented} - pledged_keys(steam_id)


def enforce_ownership() -> bool:
    """le contrôle de la voiture conduite n'a de sens que si la concession vend au moins une voiture."""
    return db.session.query(RpCar.id).filter_by(on_sale=True).first() is not None


def on_catalogue(key: str) -> bool:
    return db.session.query(RpCar.id).filter_by(key=key).first() is not None


def can_get_car(steam_id: str) -> bool:
    """le joueur a de quoi acheter ou louer au moins une voiture."""
    p, cfg = db.session.get(RpPlayer, steam_id), load_config()
    if p is None or p.frozen:
        return False
    return any(p.balance >= (rental_price(c, cfg) or c.price) for c in RpCar.query.filter_by(on_sale=True))


def delete_player(steam_id: str) -> None:
    """droit à l'effacement : toutes les lignes du joueur disparaissent (le grand livre compris). Seule reste une trace minimale
    sous empreinte non réversible (points de permis, dette, gel) pour qu'effacer puis recréer le compte n'efface pas une sanction
    (intérêt légitime du serveur ; aucun nom, aucun Steam ID en clair)."""
    from .models import RpDevice, RpLinkCode, RpMission, RpTombstone
    p = db.session.get(RpPlayer, steam_id)
    if p:
        loan = open_loan(steam_id)
        unpaid = sum(f.amount for f in RpFine.query.filter_by(steam_id=steam_id, state="unpaid")) + (loan.due if loan else 0)
        key = token_hash("rp:" + steam_id)
        if p.points < int(load_config()["licence_points"]) or p.balance - unpaid < 0 or p.frozen:
            t = db.session.get(RpTombstone, key) or RpTombstone(key=key)
            t.points, t.balance, t.frozen = p.points, min(0, p.balance - unpaid), p.frozen
            db.session.add(t)
    from .models import RpInsurance, RpLoan, RpRental, RpStamp
    for model in (RpMessage, RpFine, RpMission, RpOwnership, RpTransaction, RpDevice, RpLinkCode, RpStamp, RpInsurance,
                  RpRental, RpLoan):
        model.query.filter_by(steam_id=steam_id).delete()
    if p:
        db.session.delete(p)


def export_player(steam_id: str) -> dict:
    """droit d'accès : tout ce que le serveur garde sur le joueur."""
    from .models import RpDevice, RpInsurance, RpLoan, RpMission, RpRental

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
        "insurance": rows(RpInsurance, "until"),
        "rentals": rows(RpRental, "car_id", "until"),
        "loans": rows(RpLoan, "id", "car_id", "total", "due", "deadline", "created_at"),
    }


def stamp(steam_id: str, zone) -> bool:
    """passeport Eifel : premier arrêt à ce lieu = tampon + prime ; tous les lieux = bonus. Vrai si nouveau tampon."""
    from .models import RpStamp, RpZone
    if RpStamp.query.filter_by(steam_id=steam_id, zone_id=zone.id).first():
        return False
    db.session.add(RpStamp(steam_id=steam_id, zone_id=zone.id))
    db.session.flush()
    cfg = load_config()
    total = RpZone.query.filter_by(kind="landmark", enabled=True).count()
    count = RpStamp.query.filter_by(steam_id=steam_id).count()
    if cfg["stamp_reward"]:
        post(steam_id, int(cfg["stamp_reward"]), "stamp", ref=zone.name[:40])
    message(steam_id, "stamp", place=zone.name, count=count, total=total)
    if total and count >= total and cfg["passport_bonus"]:
        post(steam_id, int(cfg["passport_bonus"]), "stamp", ref="passeport complet")
        message(steam_id, "passport_done", amount=int(cfg["passport_bonus"]))
    return True
