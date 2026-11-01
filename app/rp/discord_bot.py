"""Bot Discord du RP, sans bibliothèque : commandes slash reçues par HTTP (« Interactions Endpoint URL » de l'application
Discord) et vérifiées en Ed25519 avec le vérificateur du panneau ; messages privés envoyés par l'API REST avec le jeton du bot.

Variables : RP_DISCORD_PUBLIC_KEY (clé publique de l'application, hexadécimal), RP_DISCORD_APP_ID, RP_DISCORD_BOT_TOKEN (secret).
Commandes : /rp solde, /rp amendes, /rp garage, /rp missions, /rp payer <joueur> <montant>, /rp lier <code>.
Réponses éphémères (visibles du seul joueur) : rien de personnel n'apparaît dans le salon.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.request

from app.services import ed25519
from app.services.database import db

from . import economy
from .models import RpCar, RpFine, RpLinkCode, RpMission, RpOwnership, RpPlayer, _utcnow, token_hash

log = logging.getLogger(__name__)
API = "https://discord.com/api/v10"
MAX_SKEW_S = 300          # requête rejouée trop tard : refusée
EPHEMERAL = 64

COMMANDS = [{
    "name": "rp", "description": "Ton compte RP", "type": 1,
    "description_localizations": {"en-US": "Your RP account", "en-GB": "Your RP account"},
    "options": [
        {"type": 1, "name": "solde", "description": "Solde, points de permis et amendes"},
        {"type": 1, "name": "amendes", "description": "Amendes à payer"},
        {"type": 1, "name": "garage", "description": "Tes voitures"},
        {"type": 1, "name": "missions", "description": "Tes dernières missions"},
        {"type": 1, "name": "payer", "description": "Envoyer de l'argent à un joueur", "options": [
            {"type": 6, "name": "joueur", "description": "Le joueur à payer", "required": True},
            {"type": 4, "name": "montant", "description": "Montant", "required": True, "min_value": 1}]},
        {"type": 1, "name": "amende", "description": "Police : amende à un joueur à côté de toi", "options": [
            {"type": 6, "name": "joueur", "description": "Le joueur", "required": True},
            {"type": 4, "name": "montant", "description": "Montant", "required": True, "min_value": 1},
            {"type": 3, "name": "motif", "description": "Motif", "required": True, "max_length": 80}]},
        {"type": 1, "name": "poursuite", "description": "Police : lancer une poursuite", "options": [
            {"type": 6, "name": "joueur", "description": "Le joueur", "required": True}]},
        {"type": 1, "name": "lier", "description": "Lier Discord à ton compte RP (code de la page RP du panneau)", "options": [
            {"type": 3, "name": "code", "description": "Code à 8 caractères", "required": True, "max_length": 16}]},
    ],
}]

T = {
    "fr": dict(unlinked="Ton Discord n'est pas lié. Va sur la page RP du panneau, « Lier Discord », puis `/rp lier <code>`.",
               linked="Discord lié au compte RP de {name}.", bad_code="Code inconnu ou expiré.",
               balance="Solde : **{balance} {cur}** · permis : {points} points · amendes à payer : {fines} ({total} {cur})",
               no_fines="Aucune amende à payer.", fine="#{id} · {reason} · {amount} {cur} · {detail}",
               no_cars="Aucune voiture.", no_missions="Aucune mission.", mission="{kind} · {state} · {paid} {cur}",
               paid="Paiement envoyé : {amount} {cur} à {name}.", pay_err="Paiement refusé : {why}.",
               why=dict(self="pas à toi-même", amount="montant invalide", unknown="ce joueur n'a pas de compte RP",
                        balance="solde insuffisant", frozen="compte gelé", not_police="réservé à la police",
                        far="vous n'êtes pas côte à côte en jeu", busy="déjà poursuivi"), unknown="Commande inconnue.",
               police_ok="Fait.", police_err="Refusé : {why}.",
               busy="Trop de commandes, attends une minute."),
    "en": dict(unlinked="Your Discord isn't linked. Open the RP page of the panel, « Link Discord », then `/rp lier <code>`.",
               linked="Discord linked to {name}'s RP account.", bad_code="Unknown or expired code.",
               balance="Balance: **{balance} {cur}** · licence: {points} points · unpaid fines: {fines} ({total} {cur})",
               no_fines="No unpaid fines.", fine="#{id} · {reason} · {amount} {cur} · {detail}",
               no_cars="No cars.", no_missions="No missions.", mission="{kind} · {state} · {paid} {cur}",
               paid="Payment sent: {amount} {cur} to {name}.", pay_err="Payment refused: {why}.",
               why=dict(self="not to yourself", amount="invalid amount", unknown="this player has no RP account",
                        balance="not enough money", frozen="account frozen", not_police="police only",
                        far="you are not next to each other in game", busy="already being chased"), unknown="Unknown command.",
               police_ok="Done.", police_err="Refused: {why}.",
               busy="Too many commands, wait a minute."),
}


_seen: dict[str, float] = {}          # identifiants d'interaction déjà traités (rejeu refusé)
_calls: dict[str, list[float]] = {}   # commandes récentes par utilisateur Discord
_dm_sent: dict[str, list[float]] = {}
_dm_queue: "queue.Queue" = None
PER_USER_MIN = 20
DM_PER_HOUR = 10


def md_escape(text: str) -> str:
    """neutralise le Markdown de Discord (liens masqués, mentions, gras…) : un nom de joueur ne devient jamais un lien piégé."""
    import re
    return re.sub(r"([\\`*_~|\[\]()<>#@>-])", r"\\\1", text or "")


def _recent(store: dict, key: str, window: float, limit: int) -> bool:
    """vrai si la clé a déjà atteint sa limite dans la fenêtre ; sinon note l'appel."""
    now = time.monotonic()
    hits = [t for t in store.get(key, []) if now - t < window]
    if len(hits) >= limit:
        store[key] = hits
        return True
    store[key] = hits + [now]
    if len(store) > 5000:
        store.clear()
    return False


def configured() -> bool:
    return bool(os.environ.get("RP_DISCORD_PUBLIC_KEY"))


def verify_request(signature_hex: str, timestamp: str, body: bytes) -> bool:
    """signature Discord : Ed25519(clé publique de l'application, timestamp + corps). Horodatage trop vieux refusé."""
    try:
        key = bytes.fromhex(os.environ.get("RP_DISCORD_PUBLIC_KEY", ""))
        sig = bytes.fromhex(signature_hex or "")
        ts = int(timestamp)
    except (ValueError, TypeError):
        return False
    if abs(time.time() - ts) > MAX_SKEW_S:
        return False
    return ed25519.verify(key, timestamp.encode() + body, sig)


def _reply(text: str) -> dict:
    return {"type": 4, "data": {"content": text[:1900], "flags": EPHEMERAL, "allowed_mentions": {"parse": []}}}


def _lang(locale: str | None) -> str:
    return "fr" if (locale or "").startswith("fr") else "en"


def handle(payload: dict) -> dict:
    """répond à une interaction déjà authentifiée."""
    if payload.get("type") == 1:
        return {"type": 1}  # PING de Discord à l'enregistrement de l'URL
    if payload.get("type") != 2:
        return _reply("?")
    user = (payload.get("member") or {}).get("user") or payload.get("user") or {}
    uid = str(user.get("id") or "")
    t = T[_lang(payload.get("locale"))]
    iid = str(payload.get("id") or "")
    if iid:
        now = time.monotonic()
        if iid in _seen:
            return _reply(t["unknown"])  # interaction rejouée
        for k in [k for k, v in _seen.items() if now - v > 600]:
            del _seen[k]
        _seen[iid] = now
    if uid and _recent(_calls, uid, 60, PER_USER_MIN):
        return _reply(t["busy"])
    data = payload.get("data") or {}
    sub = (data.get("options") or [{}])[0]
    name = sub.get("name")
    opts = {o.get("name"): o.get("value") for o in sub.get("options") or []}

    if name == "lier":
        code = str(opts.get("code") or "").strip().upper().replace("-", "").replace(" ", "")
        row = db.session.get(RpLinkCode, token_hash(code)) if code else None
        if row is None or row.purpose != "discord" or row.expires_at < _utcnow():
            return _reply(t["bad_code"])
        p = economy.player(row.steam_id)
        if p is None:
            return _reply(t["bad_code"])
        RpPlayer.query.filter_by(discord_id=uid).update({"discord_id": None})  # un Discord = un seul compte RP
        p.discord_id = uid
        db.session.delete(row)
        db.session.commit()
        return _reply(t["linked"].format(name=p.name))

    p = RpPlayer.query.filter_by(discord_id=uid).first() if uid else None
    if p is None or not p.consented():
        return _reply(t["unlinked"])
    cur = economy.currency()
    if name == "solde":
        unpaid = RpFine.query.filter_by(steam_id=p.steam_id, state="unpaid").all()
        return _reply(t["balance"].format(balance=p.balance, cur=cur, points=p.points, fines=len(unpaid),
                                          total=sum(f.amount for f in unpaid)))
    if name == "amendes":
        rows = RpFine.query.filter_by(steam_id=p.steam_id, state="unpaid").order_by(RpFine.id.desc()).limit(15).all()
        return _reply("\n".join(t["fine"].format(id=f.id, reason=f.reason, amount=f.amount, cur=cur, detail=f.detail or "")
                                for f in rows) or t["no_fines"])
    if name == "garage":
        cars = (db.session.query(RpCar).join(RpOwnership, RpOwnership.car_id == RpCar.id)
                .filter(RpOwnership.steam_id == p.steam_id).all())
        return _reply("\n".join(f"· {c.label}" for c in cars) or t["no_cars"])
    if name == "missions":
        rows = RpMission.query.filter_by(steam_id=p.steam_id).order_by(RpMission.id.desc()).limit(10).all()
        return _reply("\n".join(t["mission"].format(kind=m.kind, state=m.state, paid=m.paid or 0, cur=cur) for m in rows)
                      or t["no_missions"])
    if name == "payer":
        target = RpPlayer.query.filter_by(discord_id=str(opts.get("joueur") or "")).first()
        try:
            amount = int(opts.get("montant"))
        except (TypeError, ValueError):
            amount = 0
        res = economy.transfer(p.steam_id, target.steam_id if target else "", amount) if target else "unknown"
        db.session.commit()
        if res == "ok":
            return _reply(t["paid"].format(amount=amount, cur=cur, name=target.name))
        return _reply(t["pay_err"].format(why=t["why"].get(res, res)))
    if name in ("amende", "poursuite"):
        from . import police
        target = RpPlayer.query.filter_by(discord_id=str(opts.get("joueur") or "")).first()
        if target is None:
            res = "unknown"
        elif name == "amende":
            try:
                amount = int(opts.get("montant"))
            except (TypeError, ValueError, OverflowError):
                amount = 0
            res = police.give_fine(p.steam_id, target.steam_id, amount, str(opts.get("motif") or ""))
        else:
            res = police.start_chase(p.steam_id, target.steam_id)
        db.session.commit()
        return _reply(t["police_ok"] if res == "ok" else t["police_err"].format(why=t["why"].get(res, res)))
    return _reply(t["unknown"])


def _api(method: str, path: str, body: dict | None = None) -> dict | None:
    token = os.environ.get("RP_DISCORD_BOT_TOKEN", "")
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bot " + token, "Content-Type": "application/json",
                                          "User-Agent": "EvoPanel-RP (https://evopanel.zyphro.fr, 1)"})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def register_commands() -> int:
    """déclare /rp auprès de Discord (à refaire si COMMANDS change) ; renvoie le nombre de commandes."""
    app_id = os.environ.get("RP_DISCORD_APP_ID", "")
    if not app_id.isdigit() or not os.environ.get("RP_DISCORD_BOT_TOKEN"):
        raise RuntimeError("RP_DISCORD_APP_ID et RP_DISCORD_BOT_TOKEN requis")
    res = _api("PUT", f"/applications/{app_id}/commands", COMMANDS)
    return len(res or [])


def dm_async(discord_id: str | None, text: str) -> None:
    """message privé au joueur (amende, paiement reçu) : une seule file et un seul fil d'envoi, DM_PER_HOUR par joueur au plus
    (un virement de 1 en boucle ne spamme pas) ; un échec n'empêche jamais le jeu."""
    global _dm_queue
    if not discord_id or not os.environ.get("RP_DISCORD_BOT_TOKEN"):
        return
    if _recent(_dm_sent, discord_id, 3600, DM_PER_HOUR):
        return
    if _dm_queue is None:
        import queue
        _dm_queue = queue.Queue(maxsize=200)

        def run():
            while True:
                rid, body = _dm_queue.get()
                try:
                    ch = _api("POST", "/users/@me/channels", {"recipient_id": rid})
                    _api("POST", f"/channels/{ch['id']}/messages", {"content": body[:1900], "allowed_mentions": {"parse": []}})
                except Exception as e:  # MP fermés, jeton révoqué… : journalisé, sans plus
                    log.info("RP : MP Discord non envoyé (%s)", type(e).__name__)
        threading.Thread(target=run, name="rp-discord-dm", daemon=True).start()
    try:
        _dm_queue.put_nowait((discord_id, text))
    except Exception:
        pass  # file pleine : on perd ce message plutôt que de bloquer le jeu
