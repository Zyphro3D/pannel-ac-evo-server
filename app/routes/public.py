import hashlib
import os
import re
import secrets
import time
import json as _json
from datetime import datetime, timedelta, timezone
from pathlib import Path

_MEDIA_ROOT = Path(__file__).parent.parent.parent / "media"

from flask import Blueprint, render_template, redirect, url_for, request, flash, current_app, send_from_directory, abort, session
from flask_babel import _, get_locale
from sqlalchemy.orm import selectinload as _pub_selectinload
from flask_login import current_user, login_required
from app import limiter

from app.models import Driver, Event, EventRegistration, Server, SessionResult, EventStatus, RegStatus, DriverStatus, LapRecord, LapArchive, TrackMeta
from app.routes.auth import _validate_password
from app.services.i18n import current_lang
from app.services.database import db
from app.services.process_manager import get_status, get_player_history
from app.services.results_parser import get_parsed, group_sessions as _group_sessions
from app.services.server_config import get_running_server_info, CAR_CATEGORY_ORDER as _CAT_ORDER

public_bp = Blueprint("public", __name__)

_INGAME_RE = re.compile(r'^[A-Za-z0-9_\-. ]{2,30}\Z')  # espace simple seulement : ni tabulation ni retour à la ligne (sujet des mails, chat du jeu)


def _now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _require_email_confirmation() -> bool:
    return os.environ.get("REQUIRE_EMAIL_CONFIRMATION", "false").lower() == "true"


def _send_confirmation_email(driver):
    from app.services import mailer
    token = secrets.token_urlsafe(32)
    driver.email_confirm_token         = hashlib.sha256(token.encode()).hexdigest()
    driver.email_confirm_token_expires = _now_utc() + timedelta(hours=48)
    db.session.commit()
    mailer.send_email_confirmation(driver, token)


@public_bp.route("/")
@limiter.limit("60 per minute")
def index():
    servers = (Server.query
               .filter_by(is_enabled=True)
               .order_by(Server.sort_order, Server.id)
               .all())

    statuses     = {}
    server_infos = {}
    player_histories = {}
    for srv in servers:
        st = get_status(srv.id)
        statuses[srv.id]     = st
        server_infos[srv.id] = get_running_server_info(srv.id) if st["running"] else None
        player_histories[srv.id] = _json.dumps(get_player_history(srv.id)[-30:]) if st["running"] else "[]"

    # Enrichir les infos serveur avec l'image bannière du circuit en cours
    for srv in servers:
        si = server_infos.get(srv.id)
        if si:
            slug = si.get("track_slug", "")
            banner = _MEDIA_ROOT / "circuits" / f"{slug}.webp"
            si["banner_image"] = f"circuits/{slug}.webp" if slug and banner.exists() else ""

    now = _now_utc()
    ongoing = (Event.query
               .filter_by(status=EventStatus.PUBLISHED)
               .filter(Event.date < now)
               .order_by(Event.date.desc())
               .all())

    from zoneinfo import ZoneInfo as _ZI
    from babel.dates import format_date as _babel_fmt_date
    _panel_tz = _ZI(current_app.config.get("PANEL_TIMEZONE", "Europe/Paris"))
    _loc = str(get_locale())

    def _ev_dict(ev):
        local_dt = ev.date.replace(tzinfo=timezone.utc).astimezone(_panel_tz)
        parts  = (ev.circuit or "").split("|")
        tslug  = parts[0].strip().lower().replace(" ", "_") if parts else ""
        tpath  = _MEDIA_ROOT / "circuits" / f"{tslug}.webp"
        conf   = sum(1 for r in ev.registrations if r.status == RegStatus.CONFIRMED)
        total  = ev.total_minutes
        h, m   = divmod(total, 60)
        return {
            "ev":        ev,
            "day":       local_dt.strftime("%d"),
            "month":     _babel_fmt_date(local_dt, format="MMM", locale=_loc).rstrip("."),
            "time":      local_dt.strftime("%H:%M"),
            "duration":  f"{h}h{m:02d}" if h else f"{m} min",
            "track_img": f"circuits/{tslug}.webp" if tslug and tpath.exists() else "",
            "confirmed": conf,
            "fill_pct":  min(100, round(conf / ev.max_drivers * 100)) if ev.max_drivers else 0,
        }

    raw_upcoming = (Event.query
                    .filter_by(status=EventStatus.PUBLISHED)
                    .filter(Event.date >= now)
                    .options(_pub_selectinload(Event.registrations))
                    .order_by(Event.date)
                    .limit(5)
                    .all())
    upcoming = [_ev_dict(ev) for ev in raw_upcoming]

    my_regs = {}
    if current_user.is_authenticated and current_user.is_pilot:
        for reg in EventRegistration.query.filter_by(driver_id=current_user.id).all():
            my_regs[reg.event_id] = reg

    recent_rows = (SessionResult.query
                   .order_by(SessionResult.received_at.desc())
                   .limit(50).all())
    recent_sessions = []
    for r in recent_rows:
        try:
            parsed = get_parsed(r)
        except Exception:
            parsed = {}
        if not parsed.get("standings") or not any(
            s.get("best_lap_ms") or s.get("fastest_lap_ms") for s in parsed["standings"]
        ):
            continue
        recent_sessions.append({"id": r.id, "received_at": r.received_at,
                                 "source": r.source, "parsed": parsed,
                                 "config_name": r.config_name,
                                 "run_id": r.run_id})
        if len(recent_sessions) >= 4:
            break

    # Enrichir les résultats récents avec l'image de la voiture du vainqueur
    if recent_sessions:
        from app.models import CarMeta
        # Collecte tous les noms de voiture vainqueurs en une passe, puis charge en 1 requête
        winner_names = {
            (s["parsed"].get("standings") or [{}])[0].get("car", "")
            for s in recent_sessions
        } - {""}
        car_by_name: dict[str, CarMeta] = {}
        if winner_names:
            cms = CarMeta.query.filter(
                CarMeta.display_name.in_(winner_names), CarMeta.image_path != ""
            ).all()
            car_by_name = {cm.display_name: cm for cm in cms}
            # Fallback préfixe pour les noms sans variante (ex: "BMW M4 GT3" vs "BMW M4 GT3 Evo 2")
            missing = winner_names - set(car_by_name)
            if missing:
                for cm in CarMeta.query.filter(CarMeta.image_path != "").all():
                    for name in list(missing):
                        if cm.display_name.startswith(name + " "):
                            car_by_name.setdefault(name, cm)
                            missing.discard(name)
                    if not missing:
                        break

        for s in recent_sessions:
            standings = s["parsed"].get("standings") or []
            car_name = standings[0].get("car", "") if standings else ""
            cm = car_by_name.get(car_name)
            s["car_image"] = cm.image_path if cm else ""

            # Banner du circuit pour le fond de la carte résultat
            track_slug = (s["parsed"].get("track") or "").lower().replace(" ", "_")
            banner = _MEDIA_ROOT / "circuits" / f"{track_slug}.webp"
            s["track_banner"] = f"circuits/{track_slug}.webp" if track_slug and banner.exists() else ""

    recent_sessions, _ = _group_sessions(recent_sessions)

    from app.services import mod_assign
    mod_server_ids = {e["server"].id for e in mod_assign.public_downloads(servers)}
    return render_template("public.html",
                           mod_server_ids=mod_server_ids,
                           servers=servers,
                           statuses=statuses,
                           server_infos=server_infos,
                           player_histories=player_histories,
                           ongoing=ongoing,
                           upcoming=upcoming,
                           my_regs=my_regs,
                           recent_sessions=recent_sessions,
                           now_ts=time.time())


@public_bp.route("/register", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("public.index"))

    if request.method == "POST":
        ingame = request.form.get("ingame_name", "").strip()
        email  = request.form.get("email", "").strip().lower()
        pwd    = request.form.get("password", "")
        conf   = request.form.get("confirm", "")

        errors = []
        if not ingame:
            errors.append(_("Le nom in-game est requis."))
        elif not _INGAME_RE.match(ingame):
            errors.append(_("Nom in-game invalide (2–30 caractères)."))
        if not email or "@" not in email:
            errors.append(_("Adresse email invalide."))
        errors.extend(_validate_password(pwd))
        if pwd != conf:
            errors.append(_("Les mots de passe ne correspondent pas."))

        if not errors:
            if Driver.nom_pris(ingame):
                errors.append(_("Ce nom in-game est déjà utilisé."))
            if Driver.query.filter_by(email=email).first():
                errors.append(_("Cet email est déjà utilisé."))

        if not errors:
            driver = Driver(ingame_name=ingame, email=email, lang=current_lang())
            driver.set_password(pwd)
            db.session.add(driver)
            db.session.commit()
            from app.services import mailer, discord_notifier
            mailer.send_new_registration(driver)
            mailer.send_registration_received(driver)
            discord_notifier.safe_notify(discord_notifier.notify_new_registration, driver)
            if _require_email_confirmation():
                _send_confirmation_email(driver)
            flash(_("Inscription reçue ! Votre compte sera activé par un administrateur."), "success")
            return redirect(url_for("auth.login"))

        for e in errors:
            flash(e, "error")

    return render_template("register.html")


@public_bp.route("/confirm-email/<token>")
def confirm_email(token):
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    driver = Driver.query.filter_by(email_confirm_token=token_hash).first()
    if (not driver or not driver.email_confirm_token_expires
            or driver.email_confirm_token_expires < _now_utc()):
        flash(_("Ce lien de confirmation est invalide ou a expiré."), "error")
        return redirect(url_for("auth.login"))

    driver.email_confirmed_at          = _now_utc()
    driver.email_confirm_token         = None
    driver.email_confirm_token_expires = None
    db.session.commit()
    flash(_("Email confirmé avec succès."), "success")
    return redirect(url_for("auth.login"))


@public_bp.route("/pilot/email/resend-confirmation", methods=["POST"])
@login_required
@limiter.limit("3 per hour")
def resend_email_confirmation():
    if not current_user.is_pilot:
        return redirect(url_for("admin.server"))
    if not current_user.is_email_confirmed:
        _send_confirmation_email(current_user)
        flash(_("Email de confirmation renvoyé."), "success")
    return redirect(url_for("public.pilot_dashboard"))


@public_bp.route("/pilot/dashboard")
def pilot_dashboard():
    if not current_user.is_authenticated:
        return redirect(url_for("auth.login"))
    if not current_user.is_pilot:
        return redirect(url_for("admin.server"))

    regs = (EventRegistration.query
            .filter_by(driver_id=current_user.id)
            .options(_pub_selectinload(EventRegistration.event))
            .join(Event)
            .order_by(Event.date.asc())
            .all())

    now = _now_utc()
    upcoming_regs = [r for r in regs if r.event.date >= now]
    past_regs     = sorted([r for r in regs if r.event.date < now], key=lambda r: r.event.date, reverse=True)

    registered_ids = {r.event_id for r in regs}
    q = (Event.query
         .filter_by(status=EventStatus.PUBLISHED, is_public=False)
         .filter(Event.date >= now)
         .options(_pub_selectinload(Event.registrations)))
    if registered_ids:
        q = q.filter(Event.id.notin_(registered_ids))
    available = q.order_by(Event.date).all()

    return render_template("pilot_dashboard.html",
                           upcoming_regs=upcoming_regs,
                           past_regs=past_regs,
                           available=available,
                           require_email_confirmation=_require_email_confirmation())


def _fmt_lap_ms(ms: int) -> str:
    minutes, rest = divmod(int(ms), 60000)
    seconds, millis = divmod(rest, 1000)
    return f"{minutes}:{seconds:02d}.{millis:03d}"


def build_pilot_circuit_overview(steam_id: str) -> list:
    """Un élément par circuit actif où le pilote a au moins un temps enregistré
    (LapRecord récents + LapArchive compactés), même forme que
    leaderboard.build_circuit_overview() pour réutiliser le même gabarit de carte."""
    from app.routes.leaderboard import not_invalid_lap_filter
    best_by_track: dict[str, dict] = {}
    count_by_track: dict[str, int] = {}

    for lap in LapRecord.query.filter_by(steam_id=steam_id).filter(not_invalid_lap_filter()).all():
        tv = lap.track_value
        count_by_track[tv] = count_by_track.get(tv, 0) + 1
        if tv not in best_by_track or lap.lap_time_ms < best_by_track[tv]["time_ms"]:
            best_by_track[tv] = {"time_ms": lap.lap_time_ms, "time": _fmt_lap_ms(lap.lap_time_ms)}

    for arc in LapArchive.query.filter_by(steam_id=steam_id).all():
        tv = arc.track_value
        count_by_track[tv] = count_by_track.get(tv, 0) + arc.lap_count
        if tv not in best_by_track or arc.best_lap_ms < best_by_track[tv]["time_ms"]:
            best_by_track[tv] = {"time_ms": arc.best_lap_ms, "time": _fmt_lap_ms(arc.best_lap_ms)}

    overview = []
    for tm in TrackMeta.query.filter_by(is_active=True).order_by(TrackMeta.track_name).all():
        overview.append({
            "track_meta": tm,
            "best": best_by_track.get(tm.track_value),
            "total": count_by_track.get(tm.track_value, 0),
        })
    overview.sort(key=lambda c: (c["best"] is None, c["track_meta"].track_name))
    return overview


def get_pilot_circuit_entries(track_meta, steam_id: str, category: str | None = None):
    """Tous les temps du pilote sur ce circuit (LapRecord + tours dépliés des
    LapArchive), + options de filtre catégorie. Même contrat de retour que
    leaderboard.get_circuit_entries() (entries triées, filter_options).

    LapRecord.car est le slug brut du modèle de voiture (ex: "ks_ferrari_296_gt3"),
    pas un slug CarMeta (qui ne référence que les presets configurés côté serveur,
    ex: "preset_695b_mech_1" — deux espaces de nommage disjoints). On passe donc
    par le nom d'affichage (get_car_name, déjà utilisé pour l'historique) pour
    retrouver la catégorie/PI via le même lookup que leaderboard.py."""
    from app.services.kspkg_reader import get_car_name
    from app.routes.leaderboard import build_car_lookup, not_invalid_lap_filter
    from app.services.results_parser import lap_is_valid

    car_lookup = build_car_lookup()

    def _entry(car_slug, time_ms, date_display, s1_ms=None, s2_ms=None, s3_ms=None):
        display = get_car_name(car_slug)
        info = car_lookup.get(display, {})
        return {
            "time_ms": time_ms,
            "time": _fmt_lap_ms(time_ms),
            "car": display,
            "p1": info.get("p1", ""),
            "pi": info.get("pi", 0),
            "date_display": date_display,
            "s1": _fmt_lap_ms(s1_ms) if s1_ms else None,
            "s2": _fmt_lap_ms(s2_ms) if s2_ms else None,
            "s3": _fmt_lap_ms(s3_ms) if s3_ms else None,
        }

    entries = [
        _entry(lap.car, lap.lap_time_ms, lap.recorded_at.strftime("%d/%m/%Y"),
               lap.sector1_ms, lap.sector2_ms, lap.sector3_ms)
        for lap in (LapRecord.query.filter_by(steam_id=steam_id, track_value=track_meta.track_value)
                    .filter(not_invalid_lap_filter()).all())
    ]
    for arc in LapArchive.query.filter_by(steam_id=steam_id, track_value=track_meta.track_value).all():
        for lap in _json.loads(arc.laps_json):
            if lap.get("f") is not None and not lap_is_valid(lap["f"]):
                continue
            entries.append(_entry(lap.get("car", ""), lap.get("t", 0), arc.period,
                                   lap.get("s1"), lap.get("s2"), lap.get("s3")))

    # Un seul temps par voiture (le meilleur) : évite d'afficher tous les tours
    # moins bons du même véhicule, non pertinent pour une vue "records perso".
    best_by_car: dict[str, dict] = {}
    for e in entries:
        if e["car"] not in best_by_car or e["time_ms"] < best_by_car[e["car"]]["time_ms"]:
            best_by_car[e["car"]] = e
    entries = sorted(best_by_car.values(), key=lambda e: e["time_ms"])

    cats_available = [c for c in _CAT_ORDER if any(e["p1"] == c for e in entries)]
    filter_options = {"categories": cats_available}

    filtered = [e for e in entries if e["p1"] == category] if category else entries
    return filtered, filter_options


@public_bp.route("/pilot/history")
@login_required
def pilot_history():
    home = url_for("public.pilot_dashboard") if current_user.is_pilot else url_for("admin.my_account")
    if not current_user.is_pilot and not current_user.is_admin:
        return redirect(url_for("admin.server"))
    if not current_user.steam_id:
        flash(_("Liez votre compte Steam pour accéder à votre historique de tours."), "warning")
        return redirect(home)

    circuits = build_pilot_circuit_overview(current_user.steam_id)
    return render_template("pilot_history.html", circuits=circuits)


@public_bp.route("/pilot/history/circuit/<int:track_id>")
@login_required
def pilot_history_circuit(track_id):
    home = url_for("public.pilot_dashboard") if current_user.is_pilot else url_for("admin.my_account")
    if not current_user.is_pilot and not current_user.is_admin:
        return redirect(url_for("admin.server"))
    if not current_user.steam_id:
        flash(_("Liez votre compte Steam pour accéder à votre historique de tours."), "warning")
        return redirect(home)

    tm = db.get_or_404(TrackMeta, track_id)
    category = request.args.get("cat") or None
    entries, filter_options = get_pilot_circuit_entries(tm, current_user.steam_id, category)

    if request.headers.get("HX-Request"):
        return render_template("_partials/pilot_circuit_results_table.html", entries=entries)

    return render_template("pilot_circuit_detail.html", track=tm, entries=entries,
                           filter_options=filter_options, category=category)


@public_bp.route("/pilot/events/<int:event_id>/register", methods=["POST"])
@login_required
def pilot_register(event_id):
    if not current_user.is_authenticated or not current_user.is_pilot:
        return redirect(url_for("auth.login"))

    if not current_user.is_approved:
        flash(_("Votre compte doit être validé avant de vous inscrire."), "error")
        return redirect(url_for("public.pilot_dashboard"))

    if _require_email_confirmation() and not current_user.is_email_confirmed:
        flash(_("Confirmez votre email avant de vous inscrire à un événement."), "error")
        return redirect(url_for("public.pilot_dashboard"))

    event = db.get_or_404(Event, event_id)
    if event.status != EventStatus.PUBLISHED:
        flash(_("Cet événement n'est pas disponible."), "error")
        return redirect(url_for("public.pilot_dashboard"))

    if EventRegistration.query.filter_by(event_id=event_id, driver_id=current_user.id).first():
        flash(_("Vous êtes déjà inscrit à cet événement."), "error")
        return redirect(url_for("public.pilot_dashboard"))

    if event.is_full:
        flash(_("Cet événement est complet."), "error")
        return redirect(url_for("public.pilot_dashboard"))

    db.session.add(EventRegistration(event_id=event_id, driver_id=current_user.id))
    db.session.commit()
    flash(_("Inscription envoyée !"), "success")
    return redirect(url_for("public.pilot_dashboard"))


@public_bp.route("/results")
@limiter.limit("60 per minute")
def results():
    from app.routes.leaderboard import build_circuit_overview, latest_laps

    initial_view = request.args.get("v", "overview")
    if initial_view not in ("overview", "laps", "results", "leaderboard", "fairplay", "rating"):
        initial_view = "overview"

    rows = (SessionResult.query
            .order_by(SessionResult.received_at.desc())
            .limit(50).all())
    sessions = []
    for r in rows:
        try:
            parsed = get_parsed(r)
        except Exception:
            parsed = {}
        sessions.append({"id": r.id, "received_at": r.received_at,
                         "source": r.source, "parsed": parsed,
                         "config_name": r.config_name,
                         "run_id": r.run_id})
    sessions, groups = _group_sessions(sessions)

    for s in sessions:
        track_slug = (s["parsed"].get("track") or "").lower().replace(" ", "_")
        banner = _MEDIA_ROOT / "circuits" / f"{track_slug}.webp"
        s["track_banner"] = f"circuits/{track_slug}.webp" if track_slug and banner.exists() else ""

    circuits = build_circuit_overview()

    from app.services import rating as _rating
    rating = _rating.build_rating(lambda: SessionResult.query.order_by(SessionResult.received_at.asc()).yield_per(100))
    from app.services.fairplay import build_fairplay, MIN_LAPS, since as fairplay_since_fn
    fairplay_since = fairplay_since_fn()
    fairplay = build_fairplay(lambda: SessionResult.query.order_by(SessionResult.received_at.asc())
                              .yield_per(100))

    return render_template("results.html",
                           sessions=sessions, groups=groups,
                           circuits=circuits, laps=latest_laps(50),
                           fairplay=fairplay, fairplay_min_laps=MIN_LAPS, fairplay_since=fairplay_since,
                           rating=rating, rating_provisional_races=_rating.PROVISIONAL_RACES,
                           initial_view=initial_view)


@public_bp.route("/results/<int:result_id>")
@limiter.limit("60 per minute")
def result_detail(result_id):
    from app.models import SessionResult
    from app.services.results_parser import get_parsed
    r = db.get_or_404(SessionResult, result_id)
    parsed = get_parsed(r)
    from app.services import collision_map
    slug = collision_map.slug_for(parsed)
    cm_slug = slug if (parsed.get("hits") and collision_map.has_map(slug)) else None
    return render_template("result_detail.html", result=r, parsed=parsed, cm_slug=cm_slug)


@public_bp.route("/downloads")
@limiter.limit("60 per minute")
def downloads():
    """Page publique : ce qu'il faut installer pour rejoindre chaque serveur à mods."""
    from app.services import mod_assign
    servers = Server.query.filter_by(is_enabled=True).order_by(Server.sort_order, Server.id).all()
    return render_template("downloads.html", entries=mod_assign.public_downloads(servers))


@public_bp.route("/downloads/<int:server_id>/<path:filename>")
@limiter.limit("30 per minute")
def downloads_file(server_id, filename):
    from app.services import mod_assign
    srv = db.session.get(Server, server_id)
    if srv is None or not srv.is_enabled:
        abort(404)
    path = mod_assign.public_file(server_id, filename)
    if path is None:
        abort(404)
    return send_from_directory(path.parent, path.name, as_attachment=True)


@public_bp.route("/mods/<path:filename>/download")
@login_required
def mods_download(filename):
    from app.services.mod_scanner import list_mods
    if not any(m["filename"] == filename for m in list_mods() if m.get("ok")):
        abort(404)
    return send_from_directory(current_app.config["MODS_DIR"], filename, as_attachment=True)


@public_bp.route("/pilot/events/<int:event_id>/unregister", methods=["POST"])
@login_required
def pilot_unregister(event_id):
    if not current_user.is_authenticated or not current_user.is_pilot:
        return redirect(url_for("auth.login"))

    reg = EventRegistration.query.filter_by(event_id=event_id, driver_id=current_user.id).first()
    if reg and reg.status == RegStatus.PENDING:
        db.session.delete(reg)
        db.session.commit()
        flash(_("Désinscription effectuée."), "success")
    else:
        flash(_("Impossible de se désinscrire (inscription confirmée)."), "error")
    return redirect(url_for("public.pilot_dashboard"))


# ── Rejoindre un championnat (serveur réservé aux inscrits) ───────────────────
# Parcours court pour un joueur expulsé par registration_guard : connexion Steam, mail et pseudo,
# compte pilote validé et inscription confirmée aux manches à venir du serveur, sans attente.

_JOIN_TTL = 900   # la connexion Steam vaut 15 minutes pour finir le formulaire


def _join_server(server_id):
    srv = db.session.get(Server, server_id)
    if srv is None or not srv.is_enabled or not srv.registration_required:
        abort(404)
    return srv


def _join_events(server_id):
    from datetime import timedelta as _td
    since = _now_utc() - _td(hours=24)
    return (Event.query
            .filter(Event.server_id == server_id, Event.status == EventStatus.PUBLISHED, Event.date >= since)
            .order_by(Event.date.asc()).all())


def _join_cars(server_id) -> list[dict]:
    """Voitures proposées à l'inscription : celles de la configuration active du serveur."""
    from app.services import ace_tcp_client
    cfg = ace_tcp_client._read_active_config(server_id) or {}
    return [{"name": c["name"], "label": c.get("display_name") or c["name"]}
            for c in cfg.get("Event", {}).get("Cars", [])
            if (c.get("is_selected") or c.get("IsSelected")) and c.get("name")]


def _join_register(driver, server_id, car: str = "") -> int:
    """Inscrit le pilote, confirmé d'office, à chaque manche à venir du serveur, avec la voiture
    choisie (vérifiée par le bot à son arrivée). Retourne le nombre de manches concernées."""
    cars = {c["name"]: c["label"] for c in _join_cars(server_id)}
    n, done = 0, []
    for ev in _join_events(server_id):
        reg = EventRegistration.query.filter_by(event_id=ev.id, driver_id=driver.id).first()
        if reg is None:
            if ev.is_full:
                continue
            reg = EventRegistration(event_id=ev.id, driver_id=driver.id)
            db.session.add(reg)
        elif reg.status == RegStatus.REJECTED:
            continue      # refusé par un admin : lui seul peut revenir dessus
        reg.status = RegStatus.CONFIRMED
        if car in cars:
            reg.assigned_car, reg.car_display = car, cars[car]
        n += 1
        done.append(reg)
    db.session.commit()
    # Un mail par manche : inscription confirmée, avec la voiture (inscription ou changement)
    from app.services import mailer
    for reg in done:
        mailer.send_event_registration_confirmed(driver, reg.event, reg.car_display or "")
    return n


@public_bp.route("/join/<int:server_id>")
@limiter.limit("60 per minute")
def join(server_id):
    srv = _join_server(server_id)
    events = _join_events(server_id)
    registered, my_car = set(), ""
    if current_user.is_authenticated and current_user.is_pilot:
        regs = EventRegistration.query.filter_by(driver_id=current_user.id, status=RegStatus.CONFIRMED).all()
        registered = {r.event_id for r in regs}
        my_car = next((r.assigned_car for r in regs if r.event_id in {e.id for e in events} and r.assigned_car), "")
    pending = session.get("join_pending")
    finishing = bool(pending and pending.get("server_id") == server_id
                     and time.time() - pending.get("ts", 0) < _JOIN_TTL)
    return render_template("join.html", srv=srv, events=events, registered=registered, finishing=finishing,
                           cars=_join_cars(server_id), my_car=my_car)


@public_bp.route("/join/<int:server_id>", methods=["POST"])
@login_required
@limiter.limit("10 per minute")
def join_confirm(server_id):
    _join_server(server_id)
    if not current_user.is_pilot:
        return redirect(url_for("public.join", server_id=server_id))
    car = request.form.get("car", "")
    if _join_cars(server_id) and car not in {c["name"] for c in _join_cars(server_id)}:
        flash(_("Choisis ta voiture."), "error")
        return redirect(url_for("public.join", server_id=server_id))
    if _require_email_confirmation() and not current_user.is_email_confirmed:
        flash(_("Confirmez votre email avant de vous inscrire à un événement."), "error")
        return redirect(url_for("public.pilot_dashboard"))    # bouton « renvoyer le lien »
    n = _join_register(current_user, server_id, car)
    flash(_("Inscription confirmée à %(n)d manche(s) : tu peux rejoindre le serveur.", n=n) if n
          else _("Aucune manche ouverte pour le moment."), "success" if n else "warning")
    return redirect(url_for("public.join", server_id=server_id))


@public_bp.route("/join/<int:server_id>/steam")
@limiter.limit("10 per minute")
def join_steam(server_id):
    from app.services.steam_openid import build_auth_url
    _join_server(server_id)
    state = secrets.token_urlsafe(24)
    session["join_state"] = {"state": state, "server_id": server_id}
    return_to = url_for("public.join_steam_callback", state=state, _external=True)
    return redirect(build_auth_url(return_to, request.url_root))


@public_bp.route("/join/steam/callback")
@limiter.limit("10 per minute")
def join_steam_callback():
    from app.services.steam_openid import verify_callback
    from app.routes.auth import _login
    st = session.pop("join_state", None) or {}
    state, server_id = st.get("state"), st.get("server_id")
    steam_id = None
    if state and server_id and secrets.compare_digest(state, request.args.get("state", "")):
        steam_id = verify_callback(request.args, url_for("public.join_steam_callback", state=state, _external=True))
    if not steam_id:
        flash(_("Impossible de vérifier votre compte Steam. Réessayez."), "error")
        return redirect(url_for("public.join", server_id=server_id) if server_id else url_for("public.index"))
    _join_server(server_id)
    driver = Driver.query.filter_by(steam_id=steam_id).first()
    if driver is not None:
        if driver.status == DriverStatus.REJECTED:
            flash(_("Votre compte a été refusé."), "error")
            return redirect(url_for("public.join", server_id=server_id))
        if driver.status != DriverStatus.APPROVED:
            driver.status = DriverStatus.APPROVED   # demande de championnat : acceptée d'office
        db.session.commit()
        _login(driver)    # la page propose ensuite le choix de la voiture et « Rejoindre »
        return redirect(url_for("public.join", server_id=server_id))
    session["join_pending"] = {"steam_id": steam_id, "server_id": server_id, "ts": time.time()}
    return redirect(url_for("public.join", server_id=server_id))


@public_bp.route("/join/<int:server_id>/finish", methods=["POST"])
@limiter.limit("5 per hour")
def join_finish(server_id):
    """Création du compte pilote après la connexion Steam : pseudo et mail (obligatoire)."""
    from app.routes.auth import _login
    _join_server(server_id)
    pending = session.get("join_pending") or {}
    if pending.get("server_id") != server_id or time.time() - pending.get("ts", 0) >= _JOIN_TTL:
        flash(_("Connexion Steam expirée : recommence."), "error")
        return redirect(url_for("public.join", server_id=server_id))
    ingame = request.form.get("ingame_name", "").strip()
    email  = request.form.get("email", "").strip().lower()
    car    = request.form.get("car", "")
    errors = []
    if _join_cars(server_id) and car not in {c["name"] for c in _join_cars(server_id)}:
        errors.append(_("Choisis ta voiture."))
    if not _INGAME_RE.match(ingame):
        errors.append(_("Nom in-game invalide (2–30 caractères)."))
    if not email or "@" not in email or len(email) > 120:
        errors.append(_("Adresse email invalide."))
    if not errors and Driver.nom_pris(ingame):
        errors.append(_("Ce nom in-game est déjà utilisé."))
    if not errors and Driver.query.filter_by(email=email).first():
        errors.append(_("Cet email est déjà utilisé : connecte-toi avec ce compte puis lie ton Steam."))
    if not errors and Driver.query.filter_by(steam_id=pending["steam_id"]).first():
        errors.append(_("Ce compte Steam est déjà lié à un autre pilote."))
    if errors:
        for e in errors:
            flash(e, "error")
        return redirect(url_for("public.join", server_id=server_id))
    session.pop("join_pending", None)
    driver = Driver(ingame_name=ingame, email=email, status=DriverStatus.APPROVED,
                    steam_id=pending["steam_id"], steam_id_confirmed_at=_now_utc(), lang=current_lang())
    # Pas de mot de passe choisi : un mot de passe aléatoire, « mot de passe oublié » pour en définir un
    driver.set_password(secrets.token_urlsafe(32))
    db.session.add(driver)
    db.session.commit()
    from app.services import discord_notifier, mailer
    discord_notifier.safe_notify(discord_notifier.notify_new_registration, driver)
    mailer.send_registration_approved(driver)     # compte créé et validé d'office
    if _require_email_confirmation():
        _send_confirmation_email(driver)
        _login(driver)
        flash(_("Confirmez votre email avant de vous inscrire à un événement."), "warning")
        return redirect(url_for("public.pilot_dashboard"))
    _login(driver)
    n = _join_register(driver, server_id, car)
    flash(_("Bienvenue %(name)s ! Inscription confirmée à %(n)d manche(s) : tu peux rejoindre le serveur.",
            name=ingame, n=n), "success")
    return redirect(url_for("public.join", server_id=server_id))
