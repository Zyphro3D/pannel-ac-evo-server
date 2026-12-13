"""Routes du module RP (toutes répondent 404 tant que RP_ENABLED est faux).

- /api/rp/v1/…  : agent du joueur (ZCoach). Sans session navigateur : exempté de CSRF, authentifié par jeton d'appareil.
- /rp/api/…     : actions du joueur connecté au panneau (compte pilote lié à Steam).
- /admin/rp/api/… : staff (admins du panneau).
Les pages HTML viendront après validation des maquettes ; ces routes JSON portent déjà toute la logique.
"""

from __future__ import annotations

import math
import os
import secrets
from datetime import timedelta
from functools import wraps

from flask import Blueprint, abort, jsonify, request
from flask_login import current_user, login_required

from app import limiter
from app.services.database import db
from app.utils import admin_required_json, superadmin_required_json

from . import adapters, economy, enabled, guard, live, seasons
from .models import (CONSENT_VERSION, RpCar, RpDevice, RpFine, RpLinkCode, RpPlayer, RpStamp, RpZone, _utcnow, token_hash)

rp_api_bp = Blueprint("rp_api", __name__, url_prefix="/api/rp/v1")
rp_player_bp = Blueprint("rp_player", __name__, url_prefix="/rp/api")
rp_staff_bp = Blueprint("rp_staff", __name__, url_prefix="/admin/rp/api")
rp_pages_bp = Blueprint("rp_pages", __name__)


@rp_pages_bp.route("/rp")
@login_required
def player_page():
    from flask import render_template
    if not enabled():
        abort(404)
    return render_template("rp/player.html", has_steam=bool(_me()), consent_version=CONSENT_VERSION,
                           currency=economy.currency(), discord=bool(os.environ.get("RP_DISCORD_PUBLIC_KEY")))


@rp_pages_bp.route("/admin/rp")
@login_required
def staff_page():
    """page du staff ; RP coupé : la page explique comment l'activer (le lien du menu Admin reste valide)."""
    from flask import redirect, render_template, url_for
    if not getattr(current_user, "is_admin", False):
        return redirect(url_for("auth.login"))
    return render_template("rp/staff.html", rp_on=enabled(), currency=economy.currency(),
                           discord=dict(key=bool(os.environ.get("RP_DISCORD_PUBLIC_KEY")),
                                        app=bool(os.environ.get("RP_DISCORD_APP_ID")),
                                        token=bool(os.environ.get("RP_DISCORD_BOT_TOKEN"))))

MAX_SAMPLES = 64
ONLINE_S = 45  # témoin « ZCoach connecté » : appareil vu il y a moins de 45 s (télémétrie toutes les 2 s, sinon battement de ZCoach)
CODE_TTL = timedelta(minutes=10)


def _passport(sid: str) -> dict:
    """lieux tamponnés seulement : les lieux pas encore visités restent secrets (décision du 05/12), on n'en donne que le nombre."""
    rows = (db.session.query(RpZone.name, RpStamp.at).join(RpZone, RpZone.id == RpStamp.zone_id)
            .filter(RpStamp.steam_id == sid, RpZone.kind == "landmark", RpZone.enabled.is_(True))
            .order_by(RpStamp.at.desc()).all())
    total = RpZone.query.filter_by(kind="landmark", enabled=True).count()
    return dict(count=len(rows), total=total, places=[dict(name=n, at=a.isoformat()) for n, a in rows])


def _loan(sid: str) -> dict | None:
    """crédit en cours pour la page joueur, ou None."""
    loan = economy.open_loan(sid)
    if loan is None:
        return None
    car = db.session.get(RpCar, loan.car_id)
    return dict(car=car.label if car else "?", total=loan.total, due=loan.due, deadline=loan.deadline.isoformat(),
                overdue=loan.deadline < _utcnow())


def _insurance(sid: str) -> dict:
    """état de l'assurance pour la page joueur : fin (ou None), prime, durée, part couverte ; premium 0 = pas proposée."""
    cfg = economy.load_config()
    until = economy.insured_until(sid)
    return dict(until=until.isoformat() if until else None, premium=int(cfg["insurance_premium"]),
                days=int(cfg["insurance_days"]), pct=int(cfg["insurance_cover_pct"]))


def _toll_week(sid: str) -> dict:
    """passages au péage des 7 derniers jours ; zones = 0 quand le serveur n'a pas de péage (carte masquée)."""
    from sqlalchemy import func
    from .models import RpTransaction
    n, paid = (db.session.query(func.count(RpTransaction.id), func.coalesce(func.sum(RpTransaction.amount), 0))
               .filter(RpTransaction.steam_id == sid, RpTransaction.kind == "toll",
                       RpTransaction.created_at >= _utcnow() - timedelta(days=7)).one())
    default = int(economy.load_config()["toll_price"])
    tolls = RpZone.query.filter_by(kind="toll", enabled=True).all()
    # prix affiché seulement s'il est le même partout (même règle que rules.py : prix de la zone, sinon celui des barèmes)
    prices = {int(z.params.get("price") or default) for z in tolls}
    return dict(zones=len(tolls), laps=int(n), paid=-int(paid), price=prices.pop() if len(prices) == 1 else None)


def _require_enabled(f):
    @wraps(f)
    def w(*a, **k):
        if not enabled():
            abort(404)
        return f(*a, **k)
    return w


def _token_key() -> str:
    """débit compté par appareil (empreinte du jeton) : des joueurs derrière la même box ne se gênent pas."""
    auth = request.headers.get("Authorization", "")[:200]
    return "rp-dev:" + token_hash(auth) if auth else "rp-ip:" + (request.remote_addr or "")


def _err(code: str, status: int = 400):
    return jsonify(ok=False, error=code), status


def _json() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


# ── Agent du joueur ───────────────────────────────────────────────────────────

def _device() -> RpDevice | None:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer ") or len(auth) > 200:
        return None
    d = RpDevice.query.filter_by(token_hash=token_hash(auth[7:].strip()), revoked=False).first()
    return d


@rp_api_bp.route("/pair", methods=["POST"])
@limiter.limit("10 per minute; 30 per hour")
@_require_enabled
def pair():
    """échange un code de liaison (affiché sur la page RP du joueur) contre un jeton d'appareil, montré une seule fois."""
    request.max_content_length = 4096
    data = _json()
    code = str(data.get("code") or "").strip().upper().replace("-", "").replace(" ", "")
    if not code or len(code) > 16:
        return _err("code")
    row = db.session.get(RpLinkCode, token_hash(code))
    if row is None or row.purpose != "device" or row.expires_at < _utcnow():
        return _err("code", 403)
    token = secrets.token_urlsafe(32)
    p = economy.player(row.steam_id)
    db.session.add(RpDevice(steam_id=row.steam_id, token_hash=token_hash(token),
                            label=str(data.get("label") or "ZCoach")[:60]))
    db.session.delete(row)
    db.session.commit()
    return jsonify(ok=True, token=token, name=p.name if p else "", currency=economy.currency(), api=1)


def _num(v, lo, hi, default=0.0):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(f):
        return default
    return min(hi, max(lo, f))


def clean_sample(s) -> dict | None:
    """validation à la frontière : un échantillon mal formé est écarté, jamais transmis au moteur."""
    if not isinstance(s, dict):
        return None
    try:
        t = float(s["t"]); x = float(s["x"]); z = float(s["z"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (t, x, z)) or abs(x) > 1e6 or abs(z) > 1e6:
        return None
    dmg = s.get("dmg") if isinstance(s.get("dmg"), list) else []
    susp = s.get("susp") if isinstance(s.get("susp"), list) else []  # absent avant ZCoach 0.4.9 : compté 0
    # le jeu envoie des points de dégâts par zone (journal ZCoach du 05/12 : [36, 9, 25, 37, 107]) ;
    # le moteur et les tarifs comptent en zones (1 = 100 points), d'où la division
    return dict(
        t=t, x=x, y=_num(s.get("y"), -1e5, 1e5), z=z,
        speed=_num(s.get("speed"), 0, 600), car=str(s.get("car") or "")[:64],
        fuel=_num(s.get("fuel"), 0, 1000), dmg=[_num(v, 0, 200) / 100 for v in dmg[:5]], susp=[_num(v, 0, 1) for v in susp[:4]],
        g_lat=_num(s.get("g_lat"), -20, 20), g_lon=_num(s.get("g_lon"), -20, 20),
        pit=bool(s.get("pit")), status=int(_num(s.get("status"), 0, 10)),
    )


@rp_api_bp.route("/telemetry", methods=["POST"])
@limiter.limit("90 per minute", key_func=_token_key)
@_require_enabled
def telemetry():
    request.max_content_length = 64 * 1024
    dev = _device()
    if dev is None:
        return _err("token", 401)
    p = economy.player(dev.steam_id)
    if p is None or not p.consented():
        return _err("consent", 403)
    import os
    if os.environ.get("RP_REQUIRE_CONNECTED", "true").strip().lower() not in ("0", "false", "no", "off") \
            and dev.steam_id not in adapters.connected_steam_ids(guard.settings()["servers"]):  # présence invérifiable = refusée
        return _err("not_connected", 409)
    raw = _json().get("samples")
    if not isinstance(raw, list) or not raw:
        return _err("samples")
    samples = [c for c in (clean_sample(s) for s in raw[:MAX_SAMPLES]) if c]
    dev.last_seen = _utcnow()
    db.session.commit()
    seasons.tick()  # saison échue : podium payé avant les gains de cette séance
    if not samples:
        return _err("samples")
    live.mark_alive(dev.steam_id)
    return jsonify(live.ingest(dev.steam_id, samples))


ACTIONS = ("available", "pay_fine", "buy", "rent", "credit", "repay", "insurance", "mission_accept", "mission_refuse")


def _act(sid: str, action: str, body: dict) -> str:
    """une action du joueur, partagée par sa page RP et par ZCoach ; renvoie 'ok' ou le code d'erreur."""
    def num(k):
        v = body.get(k)
        return v if isinstance(v, int) and not isinstance(v, bool) else None
    if action == "available":
        economy.player(sid).available = body.get("on") is True
        return "ok"
    if action == "insurance":
        return economy.buy_insurance(sid)
    if action in ("mission_accept", "mission_refuse"):
        if num("id") is None:
            return "id"
        return live.choose(sid, num("id"), action == "mission_accept")
    if action == "repay":
        if body.get("amount") is not None and num("amount") is None:
            return "amount"
        return economy.repay_loan(sid, num("amount"))
    if num("id") is None:
        return "fields"
    if action == "pay_fine":
        return economy.pay_fine(sid, num("id"))
    return {"buy": economy.buy_car, "rent": economy.rent_car, "credit": economy.buy_car_credit}[action](sid, num("id"))


def _device_player(f):
    """routes de ZCoach : jeton d'appareil valide et règles acceptées ; l'appareil est vu (témoin de la page RP)."""
    @wraps(f)
    def w(*a, **k):
        dev = _device()
        if dev is None:
            return _err("token", 401)
        p = economy.player(dev.steam_id)
        if p is None or not p.consented():
            return _err("consent", 403)
        dev.last_seen = _utcnow()
        db.session.commit()
        return f(dev.steam_id, *a, **k)
    return w


@rp_api_bp.route("/me", methods=["POST"])
@limiter.limit("60 per minute", key_func=_token_key)
@_require_enabled
@_device_player
def device_me(sid):
    """compte RP vu depuis ZCoach (même contenu que la page RP, sans les appareils ni l'historique long)."""
    body = _json()
    if body.get("on") is not False:  # page RP ouverte mais envoi coupé : ne compte pas comme ZCoach allumé
        live.mark_alive(sid)
    if isinstance(body.get("auto_missions"), bool):  # réglage de ZCoach : la 1re offre démarre seule au départ, ou missions à accepter
        live.session(sid).auto_missions = body["auto_missions"]
    if body.get("lang") in ("fr", "en"):  # messages dans la langue de ZCoach (overlay, voix), demande du 11/12/2026
        p = economy.player(sid)
        if p is not None and p.lang != body["lang"]:
            p.lang = body["lang"]
            db.session.commit()
    d = _me_payload(sid)
    for k in ("devices", "transactions", "missions"):
        d.pop(k, None)
    return jsonify(d)


@rp_api_bp.route("/zones", methods=["POST"])
@limiter.limit("20 per minute", key_func=_token_key)
@_require_enabled
@_device_player
def device_zones(sid):
    """lieux RP actifs pour la carte de ZCoach (stations, péages, radars, garages…) : nom, type, position ; ni prix ni réglages."""
    rows = RpZone.query.filter_by(enabled=True).filter(RpZone.kind.notin_(("pickup", "dropoff"))).limit(2000).all()
    return jsonify(ok=True, zones=[dict(kind=z.kind, name=z.name, x=round(z.x, 1), z=round(z.z, 1)) for z in rows])


@rp_api_bp.route("/act", methods=["POST"])
@limiter.limit("30 per minute", key_func=_token_key)
@_require_enabled
@_device_player
def device_act(sid):
    """action depuis ZCoach : {action, id?, amount?, on?}."""
    body = _json()
    action = body.get("action")
    if action not in ACTIONS:
        return _err("action")
    res = _act(sid, action, body)
    db.session.commit()
    if action in ("buy", "rent", "credit", "repay"):
        live.session(sid).owned_at = 0.0  # la voiture compte (ou se dégage) tout de suite
    return jsonify(ok=res == "ok", error=None if res == "ok" else res)


@rp_api_bp.route("/discord", methods=["POST"])
@limiter.limit("300 per minute", key_func=lambda: "rp-discord-global")  # avant la vérification Ed25519 (coûteuse en Python pur)
@limiter.limit("120 per minute")
@_require_enabled
def discord_interactions():
    """commandes slash du bot (URL à coller dans « Interactions Endpoint URL » du portail développeur Discord)."""
    from . import discord_bot
    if not discord_bot.configured():
        abort(404)
    request.max_content_length = 8 * 1024
    raw = request.get_data(cache=True) or b""
    if not discord_bot.verify_request(request.headers.get("X-Signature-Ed25519", ""),
                                      request.headers.get("X-Signature-Timestamp", ""), raw):
        return _err("signature", 401)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _err("payload")
    return jsonify(discord_bot.handle(payload))


# ── Joueur connecté au panneau ────────────────────────────────────────────────

def _me() -> str | None:
    sid = getattr(current_user, "steam_id", None)
    return sid if sid and adapters_valid(sid) else None


def adapters_valid(sid: str) -> bool:
    from app.services.access_control import valid_steam_id
    return valid_steam_id(sid)


def _player_required(f):
    @wraps(f)
    @login_required
    def w(*a, **k):
        sid = _me()
        if not sid:
            return _err("steam_required", 403)
        return f(sid, *a, **k)
    return w


def _consented(f):
    @wraps(f)
    def w(sid, *a, **k):
        p = economy.player(sid)
        if p is None or not p.consented():
            return _err("consent", 403)
        return f(sid, p, *a, **k)
    return w


@rp_player_bp.route("/consent", methods=["POST"])
@_require_enabled
@_player_required
def consent(sid):
    """accord explicite aux règles RP (version courante) ; « lang » choisit la langue des messages."""
    data = _json()
    if data.get("accept") is not True:
        return _err("accept")
    p = economy.player(sid, name=getattr(current_user, "ingame_name", None) or getattr(current_user, "username", None),
                       create=True)
    p.consent_version, p.consent_at = CONSENT_VERSION, _utcnow()
    if data.get("lang") in ("fr", "en"):
        p.lang = data["lang"]
    db.session.commit()
    return jsonify(ok=True)


@rp_player_bp.route("/link-code", methods=["POST"])
@limiter.limit("10 per hour")
@_require_enabled
@_player_required
@_consented
def link_code(sid, p):
    """code à 8 caractères pour lier ZCoach, valable 10 minutes, montré une seule fois."""
    RpLinkCode.query.filter_by(steam_id=sid, purpose="device").delete()
    code = RpLinkCode.new_code()
    db.session.add(RpLinkCode(code_hash=token_hash(code), purpose="device", steam_id=sid, expires_at=_utcnow() + CODE_TTL))
    db.session.commit()
    return jsonify(ok=True, code=f"{code[:4]}-{code[4:]}", minutes=int(CODE_TTL.total_seconds() // 60))


@rp_player_bp.route("/discord-code", methods=["POST"])
@limiter.limit("10 per hour")
@_require_enabled
@_player_required
@_consented
def discord_code(sid, p):
    """code à taper dans Discord (/rp lier) pour relier le compte Discord au compte RP."""
    RpLinkCode.query.filter_by(steam_id=sid, purpose="discord").delete()
    code = RpLinkCode.new_code()
    db.session.add(RpLinkCode(code_hash=token_hash(code), purpose="discord", steam_id=sid, expires_at=_utcnow() + CODE_TTL))
    db.session.commit()
    return jsonify(ok=True, code=f"{code[:4]}-{code[4:]}", minutes=int(CODE_TTL.total_seconds() // 60))


@rp_player_bp.route("/devices/<int:dev_id>/revoke", methods=["POST"])
@_require_enabled
@_player_required
def revoke_device(sid, dev_id):
    d = db.session.get(RpDevice, dev_id)
    if d is None or d.steam_id != sid:
        return _err("not_found", 404)
    d.revoked = True
    db.session.commit()
    return jsonify(ok=True)


@rp_player_bp.route("/available", methods=["POST"])
@_require_enabled
@_player_required
@_consented
def available(sid, p):
    p.available = bool(_json().get("on"))
    db.session.commit()
    return jsonify(ok=True, available=p.available)


@rp_player_bp.route("/fines/<int:fine_id>/pay", methods=["POST"])
@_require_enabled
@_player_required
@_consented
def pay_fine(sid, p, fine_id):
    res = economy.pay_fine(sid, fine_id)
    db.session.commit()
    return jsonify(ok=res == "ok", error=None if res == "ok" else res)


@rp_player_bp.route("/cars/<int:car_id>/buy", methods=["POST"])
@_require_enabled
@_player_required
@_consented
def buy(sid, p, car_id):
    res = economy.buy_car(sid, car_id)
    db.session.commit()
    live.session(sid).owned_at = 0.0  # la nouvelle voiture compte tout de suite
    return jsonify(ok=res == "ok", error=None if res == "ok" else res)


@rp_player_bp.route("/cars/<int:car_id>/rent", methods=["POST"])
@_require_enabled
@_player_required
@_consented
def rent(sid, p, car_id):
    res = economy.rent_car(sid, car_id)
    db.session.commit()
    live.session(sid).owned_at = 0.0  # la voiture louée compte tout de suite
    return jsonify(ok=res == "ok", error=None if res == "ok" else res)


@rp_player_bp.route("/cars/<int:car_id>/credit", methods=["POST"])
@_require_enabled
@_player_required
@_consented
def buy_credit(sid, p, car_id):
    res = economy.buy_car_credit(sid, car_id)
    db.session.commit()
    live.session(sid).owned_at = 0.0
    return jsonify(ok=res == "ok", error=None if res == "ok" else res)


@rp_player_bp.route("/loan/repay", methods=["POST"])
@_require_enabled
@_player_required
@_consented
def loan_repay(sid, p):
    amount = (request.get_json(silent=True) or {}).get("amount")
    if amount is not None and (not isinstance(amount, int) or isinstance(amount, bool)):
        return jsonify(ok=False, error="amount")
    res = economy.repay_loan(sid, amount)
    db.session.commit()
    live.session(sid).owned_at = 0.0  # voiture dégagée tout de suite si le crédit est soldé
    return jsonify(ok=res == "ok", error=None if res == "ok" else res)


@rp_player_bp.route("/insurance", methods=["POST"])
@_require_enabled
@_player_required
@_consented
def insurance(sid, p):
    res = economy.buy_insurance(sid)
    db.session.commit()
    return jsonify(ok=res == "ok", error=None if res == "ok" else res)


@rp_player_bp.route("/transfer", methods=["POST"])
@limiter.limit("30 per hour")
@_require_enabled
@_player_required
@_consented
def transfer(sid, p):
    data = _json()
    try:
        amount = int(data.get("amount"))
    except (TypeError, ValueError, OverflowError):
        return _err("amount")
    to = str(data.get("to") or "")
    if not to and data.get("to_name"):
        found = RpPlayer.query.filter(RpPlayer.name == str(data["to_name"]).strip()[:50]).all()
        if len(found) != 1:
            return _err("unknown" if not found else "ambiguous")
        to = found[0].steam_id
    res = economy.transfer(sid, to, amount, str(data.get("note") or "")[:120])
    db.session.commit()
    return jsonify(ok=res == "ok", error=None if res == "ok" else res)


def _police(cfg: dict) -> dict:
    from .police import START_RANGE_M
    return dict(fine_max=int(cfg["police_fine_max"]), range_m=int(cfg["police_range_m"]), chase_m=int(START_RANGE_M))


def _target(data: dict) -> str | None:
    """joueur visé par son nom RP (jamais par Steam ID côté joueurs)."""
    found = RpPlayer.query.filter(RpPlayer.name == str(data.get("to_name") or "").strip()[:50]).all()
    return found[0].steam_id if len(found) == 1 else None


@rp_player_bp.route("/police/fine", methods=["POST"])
@limiter.limit("30 per hour")
@_require_enabled
@_player_required
@_consented
def police_fine(sid, p):
    from . import police
    data = _json()
    to = _target(data)
    if not to:
        return _err("unknown")
    try:
        amount = int(data.get("amount"))
    except (TypeError, ValueError, OverflowError):
        return _err("amount")
    res = police.give_fine(sid, to, amount, str(data.get("why") or ""))
    db.session.commit()
    return jsonify(ok=res == "ok", error=None if res == "ok" else res)


@rp_player_bp.route("/police/chase", methods=["POST"])
@limiter.limit("30 per hour")
@_require_enabled
@_player_required
@_consented
def police_chase(sid, p):
    from . import police
    to = _target(_json())
    if not to:
        return _err("unknown")
    res = police.start_chase(sid, to)
    db.session.commit()
    return jsonify(ok=res == "ok", error=None if res == "ok" else res)


@rp_player_bp.route("/me", methods=["GET"])
@_require_enabled
@_player_required
def me(sid):
    p = economy.player(sid)
    if p is None or not p.consented():
        return jsonify(ok=True, consented=False, consent_version=CONSENT_VERSION)
    return jsonify(_me_payload(sid))


def _me_payload(sid: str) -> dict:
    """état complet du joueur (règles acceptées) : page RP et ZCoach."""
    p = economy.player(sid)
    import re as _re
    steam_like = _re.compile(r"^7656119\d{10}$")
    from .models import RpMission, RpOwnership, RpTransaction
    seasons.tick()
    cfg, rented = economy.load_config(), economy.rentals(sid)
    cars = (db.session.query(RpCar).join(RpOwnership, RpOwnership.car_id == RpCar.id)
            .filter(RpOwnership.steam_id == sid).all())
    on_sale = RpCar.query.filter_by(on_sale=True).all()
    from . import catalogue
    img = catalogue.photos(cars + on_sale)
    return dict(
        ok=True, consented=True, name=p.name, balance=p.balance, currency=economy.currency(), points=p.points, xp=p.xp,
        available=p.available, frozen=p.frozen, role=p.role,
        police=_police(cfg) if p.role == "police" else None,
        stamps=_passport(sid),
        toll=_toll_week(sid),
        insurance=_insurance(sid),
        cars=[dict(id=c.id, key=c.key, label=c.label, klass=c.klass, img=img.get(c.id)) for c in cars],
        fines=[dict(id=f.id, reason=f.reason, amount=f.amount, points=f.points, detail=f.detail, state=f.state,
                    at=f.created_at.isoformat()) for f in RpFine.query.filter_by(steam_id=sid).order_by(RpFine.id.desc()).limit(50)],
        transactions=[dict(amount=t.amount, kind=t.kind, ref=None if steam_like.match(t.ref or "") else t.ref, note=t.note,
                           at=t.created_at.isoformat())
                      for t in RpTransaction.query.filter_by(steam_id=sid).order_by(RpTransaction.id.desc()).limit(50)],
        missions=[dict(kind=m.kind, state=m.state, reward=m.reward, paid=m.paid, at=m.created_at.isoformat())
                  for m in RpMission.query.filter_by(steam_id=sid).order_by(RpMission.id.desc()).limit(20)],
        devices=[dict(id=d.id, label=d.label, last_seen=d.last_seen.isoformat() if d.last_seen else None,
                      online=bool(d.last_seen and (_utcnow() - d.last_seen).total_seconds() < ONLINE_S))
                 for d in RpDevice.query.filter_by(steam_id=sid, revoked=False)],
        loan=_loan(sid),
        season=seasons.summary(sid),
        shop=[dict(id=c.id, key=c.key, label=c.label, price=c.price, klass=c.klass, rent=economy.rental_price(c, cfg),
                   credit=economy.credit_terms(c, cfg),
                   rented=rented[c.id].isoformat() if c.id in rented else None, img=img.get(c.id))
              for c in on_sale],
        rental_hours=int(cfg["rental_hours"]), credit_share=int(cfg["credit_share_pct"]),
    )


@rp_player_bp.route("/export", methods=["GET"])
@_require_enabled
@_player_required
def export(sid):
    resp = jsonify(economy.export_player(sid))
    resp.headers["Content-Disposition"] = 'attachment; filename="rp-mes-donnees.json"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@rp_player_bp.route("/delete", methods=["POST"])
@_require_enabled
@_player_required
def delete_me(sid):
    if _json().get("confirm") != "SUPPRIMER":
        return _err("confirm")
    economy.delete_player(sid)
    db.session.commit()
    live.drop(sid)
    return jsonify(ok=True)


# ── Staff ─────────────────────────────────────────────────────────────────────

def _actor() -> str:
    return getattr(current_user, "username", None) or "staff"


@rp_staff_bp.route("/live", methods=["GET"])
@_require_enabled
@login_required
@admin_required_json
def staff_live():
    zs = [dict(id=z.id, kind=z.kind, name=z.name, x=z.x, z=z.z, r=z.r) for z in live.zones()]
    return jsonify(ok=True, players=live.live_players(), zones=zs, presence_checked=adapters.log_tracking_active())


def _zone_from(data: dict, z: RpZone) -> str | None:
    import json
    kind = data.get("kind", z.kind)
    if kind not in RpZone.KINDS:
        return "kind"
    try:
        x, zz, r = float(data.get("x", z.x)), float(data.get("z", z.z)), float(data.get("r", z.r or 25))
    except (TypeError, ValueError):
        return "number"
    if not all(math.isfinite(v) for v in (x, zz, r)) or not 2 <= r <= 2000:
        return "number"
    name = str(data.get("name", z.name) or "").strip()[:60]
    if not name:
        return "name"
    params = data.get("params", z.params if z.params_json else {})
    params = _clean_params(kind, params)
    if params is None:
        return "params"
    z.kind, z.name, z.x, z.z, z.r = kind, name, x, zz, r
    z.params_json = json.dumps(params)[:2000]
    z.enabled = bool(data.get("enabled", True if z.enabled is None else z.enabled))
    sid = data.get("server_id", z.server_id)
    try:
        z.server_id = int(sid) if sid not in (None, "") else None
    except (TypeError, ValueError, OverflowError):
        return "server_id"
    return None


def _clean_params(kind: str, params) -> dict | None:
    """paramètres d'une zone, validés par type : une valeur mal typée (pack importé) ne doit jamais faire planter le moteur."""
    from .missions import KINDS
    if not isinstance(params, dict):
        return None
    out = {}
    for k in ("limit", "tolerance", "price"):  # price : station (au litre) ou péage (par passage)
        if k in params and params[k] not in (None, ""):
            v = params[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1000:
                return None
            out[k] = v
    if "jobs" in params:
        jobs = params["jobs"]
        if not isinstance(jobs, list) or not all(j in KINDS for j in jobs):
            return None
        out["jobs"] = list(jobs)
    if kind == "radar" and not out.get("limit"):
        return None  # un radar sans limite ne flashe jamais : refusé plutôt que muet
    return out


@rp_staff_bp.route("/basemap", methods=["GET"])
@_require_enabled
@login_required
@admin_required_json
def staff_basemap():
    """routes de la carte libre lues dans le paquet du serveur (basemap.py) ; « building » : réessayer."""
    from . import basemap, mappack
    data, state = basemap.get()
    pack = mappack.get()
    resp = jsonify(ok=True, state=state, map=data, pack=pack, can_upload=bool(getattr(current_user, "is_superadmin", False)))
    resp.headers["Cache-Control"] = "no-store"   # le pack peut changer (dépôt, retrait) : pas de copie périmée
    return resp


@rp_staff_bp.route("/basemap/image", methods=["GET"])
@_require_enabled
@login_required
@admin_required_json
def staff_basemap_image():
    """fond du pack de carte (JPEG) ; l'URL porte l'horodatage du pack, la copie du navigateur peut durer."""
    from flask import send_file
    from . import mappack
    p = mappack.image_path()
    if p is None:
        abort(404)
    resp = send_file(p, mimetype="image/jpeg", conditional=True)
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


@rp_staff_bp.route("/basemap/tool", methods=["GET"])
@_require_enabled
@login_required
@superadmin_required_json
def staff_basemap_tool():
    """outil qui fabrique le pack sur le PC qui a le jeu (app/rp/mappack_tool.py, autonome : Python + Pillow)."""
    from pathlib import Path
    from flask import send_file
    return send_file(Path(__file__).with_name("mappack_tool.py"), mimetype="text/x-python", as_attachment=True,
                     download_name="mappack_eifel.py")


@rp_staff_bp.route("/basemap/pack", methods=["POST", "DELETE"])
@_require_enabled
@login_required
@superadmin_required_json
@limiter.limit("10 per hour")
def staff_basemap_pack():
    """dépôt (zip de mappack_eifel.py) ou retrait du pack de carte ; propriétaire seulement."""
    from . import mappack
    if request.method == "DELETE":
        mappack.remove()
        return jsonify(ok=True)
    f = request.files.get("pack")
    if f is None:
        return jsonify(ok=False, error="no_file"), 400
    blob = f.stream.read(mappack.MAX_ZIP + 1)
    try:
        meta = mappack.install(blob)
    except mappack.PackError as e:
        return jsonify(ok=False, error=str(e)), 400
    return jsonify(ok=True, labels=len(meta["labels"]), poi=len(meta["poi"]))


@rp_staff_bp.route("/zones", methods=["GET", "POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_zones():
    if request.method == "POST":
        z = RpZone(kind="landmark", name="", x=0.0, z=0.0, r=25.0)
        err = _zone_from(_json(), z)
        if err:
            return _err(err)
        db.session.add(z)
        db.session.commit()
        live.invalidate_zones()
        return jsonify(ok=True, id=z.id)
    return jsonify(ok=True, zones=[dict(id=z.id, kind=z.kind, name=z.name, x=z.x, z=z.z, r=z.r, params=z.params,
                                        enabled=z.enabled, server_id=z.server_id) for z in RpZone.query.order_by(RpZone.id)])


@rp_staff_bp.route("/zones/import", methods=["POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_zones_import():
    """import d'un pack de zones (liste JSON, 500 au plus) ; une zone invalide arrête tout, rien n'est écrit."""
    request.max_content_length = 512 * 1024
    data = request.get_json(silent=True)
    items = data.get("zones") if isinstance(data, dict) else data
    if not isinstance(items, list) or not 0 < len(items) <= 500:
        return _err("zones")
    made = []
    for i, item in enumerate(items):
        z = RpZone(kind="landmark", name="", x=0.0, z=0.0, r=25.0)
        err = _zone_from(item if isinstance(item, dict) else {}, z)
        if err:
            db.session.rollback()
            return jsonify(ok=False, error=err, index=i), 400
        made.append(z)
    db.session.add_all(made)
    db.session.commit()
    live.invalidate_zones()
    return jsonify(ok=True, count=len(made))


@rp_staff_bp.route("/zones/<int:zid>", methods=["POST", "DELETE"])
@_require_enabled
@login_required
@admin_required_json
def staff_zone(zid):
    z = db.session.get(RpZone, zid)
    if z is None:
        return _err("not_found", 404)
    if request.method == "DELETE":
        from .models import RpMission
        if RpMission.query.filter((RpMission.pickup_id == zid) | (RpMission.dropoff_id == zid)).first():
            z.enabled = False  # gardée pour l'historique des missions, mais plus utilisée
        else:
            db.session.delete(z)
    else:
        err = _zone_from(_json(), z)
        if err:
            return _err(err)
    db.session.commit()
    live.invalidate_zones()
    return jsonify(ok=True)


@rp_staff_bp.route("/cars", methods=["GET", "POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_cars():
    if request.method == "POST":
        data = _json()
        key = adapters.car_key(data.get("key"))
        label = str(data.get("label") or "").strip()[:80]
        try:
            price = int(data.get("price") or 0)
        except (TypeError, ValueError, OverflowError):
            return _err("price")
        if price > 10**9:
            return _err("price")
        if not key or not label or price < 0:
            return _err("fields")
        car = RpCar.query.filter_by(key=key).first() or RpCar(key=key)
        car.label, car.price = label, price
        car.klass = str(data.get("klass") or "")[:20] or None
        car.on_sale = bool(data.get("on_sale", True))
        db.session.add(car)
        db.session.commit()
        return jsonify(ok=True, id=car.id)
    return jsonify(ok=True, cars=[dict(id=c.id, key=c.key, label=c.label, price=c.price, klass=c.klass, on_sale=c.on_sale)
                                  for c in RpCar.query.order_by(RpCar.label)])


@rp_staff_bp.route("/season", methods=["GET"])
@_require_enabled
@login_required
@admin_required_json
def staff_season():
    seasons.tick()
    return jsonify(ok=True, season=seasons.summary())


@rp_staff_bp.route("/season/close", methods=["POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_season_close():
    done = seasons.close(seasons.current(), actor=getattr(current_user, "username", "staff"))
    db.session.commit()
    return jsonify(ok=done, season=seasons.summary())


@rp_staff_bp.route("/config", methods=["GET", "POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_config():
    if request.method == "POST":
        body = _json()
        cfg = economy.save_config({k: v for k, v in body.items() if isinstance(v, (int, float, list))})
        cur = economy.save_currency(body["currency"]) if "currency" in body else economy.currency()
        return jsonify(ok=True, config=cfg, currency=cur)
    return jsonify(ok=True, config=economy.load_config(), currency=economy.currency())


@rp_staff_bp.route("/cars/fill", methods=["POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_cars_fill():
    from . import catalogue
    n = catalogue.fill()
    db.session.commit()
    return jsonify(ok=True, added=n)


@rp_staff_bp.route("/access", methods=["GET", "POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_access():
    """serveurs RP et règles d'expulsion (guard.py)."""
    from app.models import Server
    cfg = guard.save(_json()) if request.method == "POST" else guard.settings()
    rows = Server.query.order_by(Server.sort_order, Server.id).all()
    return jsonify(ok=True, access=cfg, servers=[dict(id=s.id, name=s.name) for s in rows], kicks=list(guard.history),
                   bot=adapters.log_tracking_active(),
                   # sans mot de passe admin (global, page Paramètres), le jeu ignore \kick et \to_pit : personne n'est expulsé
                   admin_password=bool(os.environ.get("SERVER_ADMIN_PASSWORD", "").strip()))


@rp_staff_bp.route("/players", methods=["GET"])
@_require_enabled
@login_required
@admin_required_json
def staff_players():
    rows = RpPlayer.query.order_by(RpPlayer.name).all()
    return jsonify(ok=True, players=[dict(steam_id=p.steam_id, name=p.name, balance=p.balance, points=p.points, xp=p.xp,
                                          frozen=p.frozen, role=p.role, consented=p.consented()) for p in rows])


@rp_staff_bp.route("/players/<steam_id>/adjust", methods=["POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_adjust(steam_id):
    data = _json()
    try:
        amount = int(data.get("amount"))
    except (TypeError, ValueError, OverflowError):
        return _err("amount")
    if abs(amount) > 10**9:
        return _err("amount")
    note = str(data.get("note") or "").strip()[:200]
    if not amount or not note:
        return _err("fields")
    if economy.player(steam_id) is None:
        return _err("not_found", 404)
    economy.post(steam_id, amount, "staff", note=note, actor=_actor())
    db.session.commit()
    return jsonify(ok=True)


@rp_staff_bp.route("/players/<steam_id>/role", methods=["POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_role(steam_id):
    p = economy.player(steam_id)
    if p is None:
        return _err("not_found", 404)
    role = _json().get("role")
    if role not in (None, "", "police"):
        return _err("role")
    p.role = role or None
    db.session.commit()
    return jsonify(ok=True, role=p.role)


@rp_staff_bp.route("/players/<steam_id>/freeze", methods=["POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_freeze(steam_id):
    p = economy.player(steam_id)
    if p is None:
        return _err("not_found", 404)
    p.frozen = bool(_json().get("on"))
    db.session.commit()
    return jsonify(ok=True, frozen=p.frozen)


@rp_staff_bp.route("/fines/<int:fine_id>/cancel", methods=["POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_cancel_fine(fine_id):
    ok = economy.cancel_fine(fine_id, _actor())
    db.session.commit()
    return jsonify(ok=ok)


@rp_staff_bp.route("/discord/register", methods=["POST"])
@_require_enabled
@login_required
@admin_required_json
def staff_discord_register():
    from . import discord_bot
    try:
        n = discord_bot.register_commands()
    except Exception as e:  # message lisible pour le staff, sans le jeton
        return jsonify(ok=False, error=type(e).__name__, detail=str(e)[:200]), 502
    return jsonify(ok=True, commands=n)


@rp_staff_bp.route("/activity", methods=["GET"])
@_require_enabled
@login_required
@admin_required_json
def staff_activity():
    """dernières amendes et transactions (journal du staff)."""
    from .models import RpTransaction
    names = {p.steam_id: p.name for p in RpPlayer.query.all()}
    fines = RpFine.query.order_by(RpFine.id.desc()).limit(50).all()
    txs = RpTransaction.query.order_by(RpTransaction.id.desc()).limit(50).all()
    return jsonify(ok=True,
                   fines=[dict(id=f.id, who=names.get(f.steam_id, "?"), reason=f.reason, amount=f.amount, points=f.points,
                               detail=f.detail, state=f.state, at=f.created_at.isoformat()) for f in fines],
                   transactions=[dict(who=names.get(t.steam_id, "?"), amount=t.amount, kind=t.kind, ref=t.ref, note=t.note,
                                      actor=t.actor, at=t.created_at.isoformat()) for t in txs])
