import logging
import os
import re
import threading
import uuid
from pathlib import Path

_env_write_lock = threading.Lock()  # protects concurrent os.environ writes in settings POST

from flask import Blueprint, current_app, render_template, redirect, url_for, request, flash, jsonify, session, send_from_directory, abort
from flask_babel import _, lazy_gettext as _l
from flask_login import current_user, login_required, login_user


from app.models import AdminAccount, Driver, DriverStatus, Event, Server, CarMeta, TrackMeta
from app.routes.auth import _validate_password
from app.services import premier_acces
from app.services.database import db
from app.services.server_config import (
    load_config, load_cars, load_events,
    list_configs, get_active_config_name, get_running_server_info,
    load_config_by_name, deployed_configs, delete_server_runtime_dir,
    ConfigJsonError, default_config,
)
from app.services.process_manager import get_status, get_server_logs
from app.services import mailer, discord_notifier, steam_updater, launch_options
from app.services import audit as _audit
from app.utils import (
    admin_required as _admin_required,
    superadmin_required as _superadmin_required,
    superadmin_required_json as _superadmin_required_json,
    is_htmx,
    htmx_redirect,
    htmx_toast as _toast,
    flash_or_toast,
)

admin_bp = Blueprint("admin", __name__)

from app.services.server_config import CAR_PROP_MAPS as _PROP_MAPS, CAR_CATEGORY_ORDER as _CATEGORY_ORDER, annotate_cars

_log = logging.getLogger(__name__)


# ── Migrations DB (appelées depuis create_app()) ───────────────────────────────

def _migrate_indexes(db):
    """Crée les index composites manquants sur les DB existantes."""
    import sqlalchemy as sa
    indexes = [
        ("ix_event_status_email_sent",       "CREATE INDEX IF NOT EXISTS ix_event_status_email_sent ON event (status, email_sent)"),
        ("ix_event_status_discord_notified",  "CREATE INDEX IF NOT EXISTS ix_event_status_discord_notified ON event (status, discord_notified)"),
        ("ix_car_meta_display_name",          "CREATE INDEX IF NOT EXISTS ix_car_meta_display_name ON car_meta (display_name)"),
        ("ix_session_result_run_id",           "CREATE INDEX IF NOT EXISTS ix_session_result_run_id ON session_result (run_id)"),
        ("ix_event_status_date",               "CREATE INDEX IF NOT EXISTS ix_event_status_date ON event (status, date)"),
        ("ix_session_result_raw_json_hash",    "CREATE INDEX IF NOT EXISTS ix_session_result_raw_json_hash ON session_result (raw_json_hash)"),
        ("ix_event_registration_driver_id",    "CREATE INDEX IF NOT EXISTS ix_event_registration_driver_id ON event_registration (driver_id)"),
    ]
    with db.engine.connect() as conn:
        for name, sql in indexes:
            try:
                conn.execute(sa.text(sql))
                conn.commit()
            except Exception as e:
                _log.warning("Index %s ignoré : %s", name, e)


def _migrate_db(db):
    """Applique les ALTER TABLE manquants sur SQLite sans casser les données existantes."""
    import sqlalchemy as sa
    engine = db.engine
    allowed_tables = {"event", "driver", "session_result"}
    allowed_columns = {
        "practice_minutes", "qualifying_minutes", "warmup_minutes", "race_minutes",
        "allowed_cars", "reset_token", "reset_token_expires", "is_public", "base_config",
        "auto_launch", "launched", "discord_notified", "cars_config",
        "config_name", "run_id", "server_id", "raw_json_hash",
    }
    cols_to_add = [
        ("event",  "practice_minutes",    "INTEGER DEFAULT 60"),
        ("event",  "qualifying_minutes",  "INTEGER DEFAULT 30"),
        ("event",  "warmup_minutes",      "INTEGER DEFAULT 10"),
        ("event",  "race_minutes",        "INTEGER DEFAULT 60"),
        ("event",  "allowed_cars",        "TEXT    DEFAULT '[]'"),
        ("driver", "reset_token",         "TEXT"),
        ("driver", "reset_token_expires", "DATETIME"),
        ("event",  "is_public",           "INTEGER DEFAULT 0"),
        ("event",  "auto_launch",          "INTEGER DEFAULT 0"),
        ("event",  "launched",            "INTEGER DEFAULT 0"),
        ("event",  "discord_notified",    "INTEGER DEFAULT 0"),
        ("event",  "cars_config",         "TEXT    DEFAULT '{}'"),
        ("event",  "base_config",         "TEXT    DEFAULT ''"),
        ("session_result", "config_name",    "TEXT"),
        ("session_result", "run_id",         "TEXT"),
        ("session_result", "server_id",      "INTEGER"),
        ("session_result", "raw_json_hash",  "VARCHAR(64)"),
    ]
    with engine.connect() as conn:
        for table, col, col_def in cols_to_add:
            try:
                if table not in allowed_tables or col not in allowed_columns:
                    raise ValueError(f"Migration non whitelistée: {table}.{col}")
                existing = [r[1] for r in conn.execute(sa.text(f"PRAGMA table_info({table})"))]
                if col not in existing:
                    conn.execute(sa.text(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}"))
                    conn.commit()
            except Exception as e:
                _log.warning("Migration %s.%s ignorée : %s", table, col, e)


def _migrate_result_hash(db):
    """Backfille raw_json_hash sur les SessionResult existants qui n'en ont pas."""
    import hashlib
    from app.models import SessionResult
    try:
        to_fill = SessionResult.query.filter(SessionResult.raw_json_hash.is_(None)).all()
        if to_fill:
            for r in to_fill:
                r.raw_json_hash = hashlib.sha256(r.raw_json.encode()).hexdigest()
            db.session.commit()
            _log.info("Migration: raw_json_hash backfillé pour %d résultats", len(to_fill))
    except Exception as e:
        db.session.rollback()
        _log.warning("_migrate_result_hash ignoré : %s", e)


def _migrate_server_discord(db):
    """Ajoute les colonnes discord_webhook_* à la table server si absentes."""
    import sqlalchemy as sa
    cols = [
        ("discord_webhook_main",   "TEXT DEFAULT ''"),
        ("discord_webhook_pilots", "TEXT DEFAULT ''"),
        ("discord_webhook_race",   "TEXT DEFAULT ''"),
        ("registration_required",  "BOOLEAN DEFAULT 0"),
        ("registration_grace_s",   "INTEGER DEFAULT 180"),
        ("local_server",           "BOOLEAN DEFAULT 0"),
    ]
    with db.engine.connect() as conn:
        existing = [r[1] for r in conn.execute(sa.text("PRAGMA table_info(server)"))]
        for col, col_def in cols:
            if col not in existing:
                try:
                    conn.execute(sa.text(f"ALTER TABLE server ADD COLUMN {col} {col_def}"))
                    conn.commit()
                except Exception as e:
                    _log.warning("Migration server.%s ignorée : %s", col, e)


def _migrate_lap_record_sectors(db):
    """Ajoute sector1_ms/2/3 à la table lap_record, facultatifs (v2.1.0+)."""
    import sqlalchemy as sa
    cols = [
        ("sector1_ms", "INTEGER"),
        ("sector2_ms", "INTEGER"),
        ("sector3_ms", "INTEGER"),
        ("lap_flags",  "INTEGER"),
    ]
    with db.engine.connect() as conn:
        existing = [r[1] for r in conn.execute(sa.text("PRAGMA table_info(lap_record)"))]
        for col, col_def in cols:
            if col not in existing:
                try:
                    conn.execute(sa.text(f"ALTER TABLE lap_record ADD COLUMN {col} {col_def}"))
                    conn.commit()
                except Exception as e:
                    _log.warning("Migration lap_record.%s ignorée : %s", col, e)


def _migrate_driver_steam_id(db):
    """Ajoute steam_id/steam_id_confirmed_at à la table driver (v1.9.0+)."""
    import sqlalchemy as sa
    cols = [
        ("steam_id",              "VARCHAR(32)"),
        ("steam_id_confirmed_at", "DATETIME"),
    ]
    with db.engine.connect() as conn:
        existing = [r[1] for r in conn.execute(sa.text("PRAGMA table_info(driver)"))]
        for col, col_def in cols:
            if col not in existing:
                try:
                    conn.execute(sa.text(f"ALTER TABLE driver ADD COLUMN {col} {col_def}"))
                    conn.commit()
                except Exception as e:
                    _log.warning("Migration driver.%s ignorée : %s", col, e)
        try:
            conn.execute(sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_driver_steam_id_unique "
                "ON driver (steam_id) WHERE steam_id IS NOT NULL"
            ))
            conn.commit()
        except Exception as e:
            _log.warning("Index ix_driver_steam_id_unique ignoré : %s", e)


def _migrate_admin_account_extra(db):
    """Ajoute email/steam_id/steam_id_confirmed_at à admin_account, facultatifs (v1.9.0+)."""
    import sqlalchemy as sa
    cols = [
        ("email",                  "VARCHAR(120)"),
        ("steam_id",               "VARCHAR(32)"),
        ("steam_id_confirmed_at",  "DATETIME"),
        ("totp_secret",            "VARCHAR(64)"),
        ("totp_enabled",           "BOOLEAN NOT NULL DEFAULT 0"),
        ("totp_recovery",          "TEXT"),
        ("totp_last_step",         "INTEGER DEFAULT 0"),
        ("session_token",          "VARCHAR(32)"),
    ]
    with db.engine.connect() as conn:
        existing = [r[1] for r in conn.execute(sa.text("PRAGMA table_info(admin_account)"))]
        for col, col_def in cols:
            if col not in existing:
                try:
                    conn.execute(sa.text(f"ALTER TABLE admin_account ADD COLUMN {col} {col_def}"))
                    conn.commit()
                except Exception as e:
                    _log.warning("Migration admin_account.%s ignorée : %s", col, e)
        try:
            conn.execute(sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_admin_account_steam_id_unique "
                "ON admin_account (steam_id) WHERE steam_id IS NOT NULL"
            ))
            conn.execute(sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_admin_account_email_unique "
                "ON admin_account (email) WHERE email IS NOT NULL"
            ))
            conn.commit()
        except Exception as e:
            _log.warning("Index admin_account (steam_id/email) ignoré : %s", e)


def _migrate_driver_email_confirmation(db):
    """Ajoute email_confirmed_at/email_confirm_token(_expires) à driver (v1.9.0+).

    Confirmation d'email facultative, activable via REQUIRE_EMAIL_CONFIRMATION.
    Les pilotes déjà existants au moment de la migration sont "grandfather" —
    on les marque confirmés immédiatement pour ne jamais les bloquer rétroactivement
    si la fonctionnalité est activée plus tard.
    """
    import sqlalchemy as sa
    cols = [
        ("email_confirmed_at",          "DATETIME"),
        ("email_confirm_token",         "VARCHAR(64)"),
        ("email_confirm_token_expires", "DATETIME"),
        ("session_token",               "VARCHAR(32)"),
        ("lang",                        "VARCHAR(5)"),
    ]
    with db.engine.connect() as conn:
        existing = [r[1] for r in conn.execute(sa.text("PRAGMA table_info(driver)"))]
        added_confirmed_at = False
        for col, col_def in cols:
            if col not in existing:
                try:
                    conn.execute(sa.text(f"ALTER TABLE driver ADD COLUMN {col} {col_def}"))
                    conn.commit()
                    if col == "email_confirmed_at":
                        added_confirmed_at = True
                except Exception as e:
                    _log.warning("Migration driver.%s ignorée : %s", col, e)
        if added_confirmed_at:
            try:
                conn.execute(sa.text(
                    "UPDATE driver SET email_confirmed_at = created_at WHERE email_confirmed_at IS NULL"
                ))
                conn.commit()
            except Exception as e:
                _log.warning("Grandfathering driver.email_confirmed_at ignoré : %s", e)


def _migrate_event_server_id(db):
    """Ajoute la colonne server_id à la table event (v1.8.3+)."""
    import sqlalchemy as sa
    with db.engine.connect() as conn:
        try:
            conn.execute(sa.text("ALTER TABLE event ADD COLUMN server_id INTEGER DEFAULT 1"))
            conn.commit()
            _log.info("Migration event.server_id : colonne ajoutée")
        except Exception:
            pass  # colonne déjà présente


def _migrate_server_http_port(db):
    """Corrige http_port 8080 → 8081 pour les installations créées avant v1.8.1."""
    import sqlalchemy as sa
    with db.engine.connect() as conn:
        try:
            result = conn.execute(sa.text(
                "UPDATE server SET http_port = 8081 WHERE http_port = 8080"
            ))
            conn.commit()
            if result.rowcount:
                _log.info(
                    "Migration http_port : %d serveur(s) mis à jour 8080→8081", result.rowcount
                )
        except Exception as e:
            _log.warning("Migration http_port ignorée : %s", e)


def _migrate_car_meta_props(db):
    """Ajoute property_2_label et property_3_label à car_meta (v1.9.0+)."""
    import sqlalchemy as sa
    with db.engine.connect() as conn:
        for col in ("property_2_label", "property_3_label"):
            try:
                conn.execute(sa.text(f"ALTER TABLE car_meta ADD COLUMN {col} VARCHAR(60) DEFAULT ''"))
                conn.commit()
                _log.info("Migration car_meta.%s : colonne ajoutée", col)
            except Exception:
                pass  # colonne déjà présente


def _migrate_car_meta_is_mod(db):
    """Ajoute is_mod à car_meta : tags manuels d'un mod (slug = nom de fichier
    .kspkg), pour que le nettoyage des entrées obsolètes (_sync_car_meta) ne les
    supprime pas comme n'importe quel résidu hors cars.json (v1.9.7+)."""
    import sqlalchemy as sa
    with db.engine.connect() as conn:
        try:
            conn.execute(sa.text("ALTER TABLE car_meta ADD COLUMN is_mod BOOLEAN DEFAULT 0"))
            conn.commit()
            _log.info("Migration car_meta.is_mod : colonne ajoutée")
        except Exception:
            pass  # colonne déjà présente



@admin_bp.route("/settings/mail-preview")
@_admin_required
@_superadmin_required
def mail_preview():
    html = mailer.render_preview(request.args.get("type", ""))
    if html is None:
        flash(_("Type d'email inconnu."), "error")
        return redirect(url_for("admin.settings", tab="notifications"))
    return html


@admin_bp.route("/settings/test-email", methods=["POST"])
@_admin_required
@_superadmin_required
def test_email():
    cfg = mailer._cfg
    to  = request.form.get("to", "").strip() or (cfg.get("admin") or [None])[0]
    result_email = mailer.send_test(to) if to else {"ok": False, "error": _("Aucune adresse destinataire")}
    if is_htmx():
        if result_email.get("ok"):
            return _toast("success", _("Email envoyé avec succès"))
        return _toast("error", _("Erreur SMTP") + " : " + str(result_email.get("error", "")))
    if result_email.get("ok"):
        flash(_("Email envoyé avec succès"), "success")
    else:
        flash(_("Erreur SMTP") + " : " + str(result_email.get("error", "")), "error")
    return redirect(url_for("admin.settings", tab="notifications"))


@admin_bp.route("/settings/test-webhook", methods=["POST"])
@_admin_required
@_superadmin_required
def test_webhook():
    channel = request.form.get("channel", "server")
    url     = (os.environ.get("DISCORD_PILOTS_WEBHOOK_URL", "")
               if channel == "pilots"
               else os.environ.get("DISCORD_WEBHOOK_URL", ""))
    result  = discord_notifier.test_webhook(url)
    if is_htmx():
        if result.get("ok"):
            return _toast("success", _("Message de test envoyé sur Discord"))
        return _toast("error", _("Erreur webhook") + " : " + str(result.get("error", "")))
    if result.get("ok"):
        flash(_("Message de test envoyé sur Discord"), "success")
    else:
        flash(_("Erreur webhook") + " : " + str(result.get("error", "")), "error")
    return redirect(url_for("admin.settings", tab="notifications"))


def _track_slug(value: str) -> str:
    value = (value or "").lower().replace("&", "and")
    value = re.sub(r"[^a-z0-9]+", "_", value).strip("_")
    return value.replace("grand_prix", "gp")


def _get_track_meta(server_config: dict, circuit_files: dict) -> dict:
    event_section = server_config.get("Event", {}) if server_config else {}
    raw    = event_section.get("SelectedTrackValue", "") or ""
    parts  = raw.split("|")
    track  = parts[0] if len(parts) > 0 else "—"
    layout = parts[1] if len(parts) > 1 else ""
    length = parts[3] if len(parts) > 3 else ""
    candidates = [
        _track_slug(f"{track}_{layout}"),
        _track_slug(layout),
        _track_slug(track),
    ]
    image = ""
    for candidate in candidates:
        if candidate in circuit_files:
            image = f"circuits/{circuit_files[candidate]}"
            break
    if not image:
        track_slug = _track_slug(track)
        for stem, fname in circuit_files.items():
            if stem == track_slug or stem.startswith(f"{track_slug}_"):
                image = f"circuits/{fname}"
                break
    return {
        "track": track,
        "layout": layout,
        "length_km": f"{float(length) / 1000:.2f} km" if str(length).replace(".", "", 1).isdigit() and float(length) else "",
        "image": image,
    }


def _get_config_summary(name: str, active_config: str, running_config: str,
                        weather_labels: dict, behavior_labels: dict, mode_labels: dict,
                        circuit_files: dict) -> dict:
    server_config  = load_config_by_name(name) or {}
    server_section = server_config.get("Server", {})
    event_section  = server_config.get("Event", {})
    sessions       = server_config.get("Sessions", {})
    selected_cars  = [c for c in event_section.get("Cars", []) if c.get("IsSelected") or c.get("is_selected")]
    track_meta     = _get_track_meta(server_config, circuit_files)
    return {
        "name":             name,
        "active":           name == active_config,
        "running":          name == running_config,
        "server_name":      server_section.get("ServerName", name),
        "max_players":      server_section.get("MaxPlayers", "—"),
        "mode":             mode_labels.get(event_section.get("SelectedSessionTypeValue"),
                                            event_section.get("SelectedSessionTypeValue", "—")),
        "weather":          weather_labels.get(event_section.get("SelectedWeatherTypeValue"), "—"),
        "behavior":         behavior_labels.get(event_section.get("SelectedWeatherBehaviorValue"), "—"),
        "track":            track_meta,
        "car_count":        len(selected_cars),
        "practice_minutes": int(sessions.get("PracticeSession", {}).get("Length", 0) or 0) // 60,
        "race_minutes":     int(sessions.get("RaceSession", {}).get("Length", 0) or 0) // 60,
    }


@admin_bp.route("/server")
@_admin_required
def server():
    if (current_user.is_superadmin and not session.get("install_prompted")
            and not steam_updater.game_server_installed(current_app.config.get("ACESERVER_DIR", "/aceserver"))):
        # Installation neuve : on propose tout de suite le téléchargement du serveur de jeu,
        # l'utilisateur n'a qu'à saisir ses identifiants Steam (bandeau ensuite s'il ferme la fenêtre).
        session["install_prompted"] = True
        return redirect(url_for("admin.settings", tab="env", install=1))
    sid           = session.get("current_server_id", 1)
    configs       = list_configs()
    active_config = get_active_config_name()
    server_view   = request.args.get("view", "status")
    if server_view == "events":          # onglet fusionné dans la page Événements (menu Admin, 29/10/2026)
        return redirect(url_for("events_admin.events_list"))
    if not configs:
        flash(_("Aucun fichier de configuration trouvé dans CONFIGS_DIR. Créez-en un via le bouton ci-dessous."), "warning")
        return render_template("server.html", config=None, cars=[], events_practice=[], events_race=[],
                               status=get_status(sid), configs=[], active_config="",
                               car_categories=[], pi_min=0.0, pi_max=999.0,
                               server_view=server_view, config_summaries=[],
                               server_events=[], current_track={})
    try:
        config = load_config()
    except ConfigJsonError as e:
        flash(
            _("Fichier de configuration invalide (%(name)s) : erreur JSON ligne %(line)s colonne %(col)s. Corrigez et sauvegardez depuis l'onglet Configuration.",
              name=e.filename, line=e.line, col=e.col),
            "error",
        )
        config = default_config()
    cars            = load_cars(sid)
    events_practice = load_events("practice")
    events_race     = load_events("race")
    # Freeroam (0.10+) : proposé seulement si le serveur installé livre la carte
    from app.services.config_builder import freeroam_settings
    _fr_events      = load_events("freeroam")
    freeroam_spawns = (_fr_events[0].get("spawns") or []) if _fr_events else []
    freeroam        = freeroam_settings((config.get("Sessions") or {}).get("FreeroamSession"))
    status          = get_status(sid)

    car_categories, pi_min, pi_max = annotate_cars(cars)
    media_circuits = Path(__file__).parent.parent.parent / "media" / "circuits"
    circuit_files  = {p.stem: p.name for p in media_circuits.glob("*.webp")} if media_circuits.exists() else {}

    weather_labels = {
        "GameModeSelectionWeatherType_CLEAR": _("Dégagé"),
        "GameModeSelectionWeatherType_OVERCAST": _("Nuageux"),
        "GameModeSelectionWeatherType_RAIN": _("Pluie"),
    }
    behavior_labels = {
        "GameModeSelectionWeatherBehaviour_STATIC": _("Statique"),
        "GameModeSelectionWeatherBehaviour_DYNAMIC": _("Dynamique"),
    }
    mode_labels = {
        "GameModeType_PRACTICE": _("Practice"),
        "GameModeType_RACE_WEEKEND": _("Race Weekend"),
        "GameModeType_FREEROAM": _("Freeroam"),
        "GameModeType_INSTANT_RACE": _("Course instantanée"),
        "GameModeType_HOTLAP": _("Tour lancé"),
        "GameModeType_RALLY": _("Rallye"),
        "GameModeType_A_TO_B": _("A vers B"),
        "GameModeType_TEST_DRIVE": _("Test drive"),
    }

    running_status = status  # reuse the get_status() result from above — avoid double call
    running_config = running_status.get("config", "") if running_status.get("running") else ""

    config_dirty = False
    if running_status.get("running") and running_config:
        if running_config != active_config:
            config_dirty = True
        try:
            cfg_path   = Path(current_app.config["CONFIGS_DIR"]) / running_config
            started_at = running_status.get("run_started_at") or 0
            if cfg_path.exists() and cfg_path.stat().st_mtime > started_at:
                config_dirty = True
        except Exception:
            pass

    def _recent_server_activity() -> list[dict]:
        keywords = (
            "connect", "disconnect", "joined", "left", "driver", "player",
            "session", "lap", "result", "start", "stop", "restart",
            "connexion", "déconnexion", "deconnexion", "pilote", "joueur",
        )
        items: list[dict] = []
        for raw in reversed((get_server_logs(180, server_id=sid) or "").splitlines()):
            line = raw.strip()
            if not line:
                continue
            low = line.lower()
            if not any(k in low for k in keywords):
                continue
            time_hint = ""
            message = line
            if len(line) > 8 and line[2:3] == ":" and line[5:6] == ":":
                time_hint, message = line[:8], line[8:].strip(" -|")
            elif len(line) > 19 and line[4:5] == "-" and line[13:14] == ":":
                time_hint, message = line[11:19], line[19:].strip(" -|")
            items.append({"time": time_hint or "—", "message": message[:150]})
            if len(items) >= 8:
                break
        return items

    config_summaries = [
        _get_config_summary(name, active_config, running_config,
                            weather_labels, behavior_labels, mode_labels, circuit_files)
        for name in configs
    ]
    current_track = _get_track_meta(config, circuit_files)
    current_event = config.get("Event", {})

    try:
        max_players = int(config.get("Server", {}).get("MaxPlayers") or 0)
    except (TypeError, ValueError):
        max_players = 0

    return render_template(
        "server.html",
        config=config,
        max_players=max_players,
        cars=cars,
        events_practice=events_practice,
        events_race=events_race,
        freeroam_available=bool(_fr_events),
        freeroam_spawns=freeroam_spawns,
        freeroam=freeroam,
        status=status,
        configs=configs,
        active_config=active_config,
        car_categories=car_categories,
        pi_min=pi_min,
        pi_max=pi_max,
        server_view=server_view,
        server_info=get_running_server_info(sid),
        config_summaries=config_summaries,
        server_events=Event.query.order_by(Event.date.asc()).all(),
        current_track=current_track,
        current_weather=weather_labels.get(current_event.get("SelectedWeatherTypeValue"), "—"),
        current_weather_key=current_event.get("SelectedWeatherTypeValue", ""),
        current_weather_behavior=behavior_labels.get(current_event.get("SelectedWeatherBehaviorValue"), "—"),
        current_mode=mode_labels.get(current_event.get("SelectedSessionTypeValue"), "—"),
        recent_server_activity=_recent_server_activity(),
        config_dirty=config_dirty,
        deployed_configs=deployed_configs(sid),
        launch_catalog=launch_options.catalog() if current_user.is_superadmin else None,
    )


# ── Helpers .env ──────────────────────────────────────────────────────────────

_ENV_SECTIONS = [
    ("panel", "Panel", [
        "PANEL_TITLE", "PANEL_BANNER_IMG", "PANEL_LOGO_IMG", "PANEL_URL",
        "PANEL_TIMEZONE", "DEFAULT_LOCALE",
        "SESSION_COOKIE_SECURE", "RESULTS_INGEST_SECRET",
        "REQUIRE_EMAIL_CONFIRMATION", "LAP_HISTORY_RETENTION_MONTHS",
    ]),
    ("accounts", _l("Comptes"), []),  # Géré via AdminAccount en base de données
    ("server", _l("Serveur"), [
        "SERVER_NAME", "SERVER_MAX_PLAYERS", "SERVER_TCP_PORT", "SERVER_UDP_PORT",
        "SERVER_DRIVER_PASSWORD", "SERVER_ADMIN_PASSWORD",
        "SERVER_ENTRY_LIST_PATH", "SERVER_RESULTS_PATH",
        "ACESERVER_TCP_HOST", "ACESERVER_TCP_PORT", "ACESERVER_HTTP_PORT",
        "ACESERVER_DIR", "CONFIGS_DIR",
        "STEAM_USERNAME",
    ]),
    ("notifications", _l("Notifications"), [
        "ACE_BOT_STEAM_ID", "ACE_BOT_CAR_MODEL", "ACE_BOT_IS_ADMIN",
        "ACE_BOT_NAME", "ACE_BOT_WELCOME_DELAY",
        "ACE_BOT_MSG_WELCOME", "ACE_BOT_MSG_DISCORD", "ACE_BOT_MSG_SITE",
        "DISCORD_WEBHOOK_URL", "DISCORD_PILOTS_WEBHOOK_URL", "DISCORD_RACE_WEBHOOK_URL",
        "DISCORD_NOTIFY_SESSION_SUMMARY", "LIVE_COLLISIONS", "DISCORD_NOTIFY_CONTACTS", "DISCORD_INVITE_URL",
        "DISCORD_MENTION_MAIN", "DISCORD_MENTION_PILOTS", "DISCORD_MENTION_RACE",
        "DISCORD_MSG_SERVER_START", "DISCORD_MSG_SERVER_STOP", "DISCORD_MSG_SERVER_CRASH",
        "DISCORD_MSG_PLAYER_JOIN", "DISCORD_MSG_PLAYER_DISCONNECT", "DISCORD_MSG_VEHICLE_CHANGE",
        "DISCORD_MSG_BEST_LAP", "DISCORD_MSG_ADMIN_ACTION", "DISCORD_MSG_SESSION_SUMMARY",
        "MAIL_SERVER", "MAIL_PORT", "MAIL_USE_TLS", "MAIL_USERNAME",
        "MAIL_PASSWORD", "MAIL_FROM", "MAIL_ADMIN",
        "RP_ENABLED", "RP_REQUIRE_CONNECTED",
        "RP_DISCORD_APP_ID", "RP_DISCORD_PUBLIC_KEY", "RP_DISCORD_BOT_TOKEN",
    ]),
]
_ENV_DESCS = {
    "PANEL_TITLE":      _l("Nom affiché dans la sidebar"),
    "PANEL_BANNER_IMG": _l("Nom de fichier dans media/banner/ (ex: banner.jpg)"),
    "PANEL_LOGO_IMG":   _l("Logo sur la bannière (ex: logo.png)"),
    "PANEL_URL":        _l("URL publique du panel (liens dans les emails)"),
    "PANEL_TIMEZONE":   _l("Fuseau horaire (ex: Europe/Paris)"),
    "SESSION_COOKIE_SECURE": _l("true si HTTPS, false si HTTP local"),
    "RESULTS_INGEST_SECRET": _l("Secret HMAC du webhook résultats (/api/results/ingest)"),
    "REQUIRE_EMAIL_CONFIRMATION": _l("Exige que les pilotes confirment leur email (lien envoyé à l'inscription) avant de pouvoir s'inscrire à un événement. Les comptes existants ne sont pas affectés rétroactivement."),
    "LAP_HISTORY_RETENTION_MONTHS": _l("Nombre de mois de conservation détaillée de l'historique des tours (temps, voiture, circuit). Au-delà, archivé en résumé mensuel compact plutôt que supprimé."),
    "ACESERVER_HTTP_PORT": _l("Port HTTP de l'API du serveur (défaut 8081)"),
    "ACESERVER_TCP_HOST":  _l("Hôte TCP ACE EVO (défaut 127.0.0.1)"),
    "ACESERVER_TCP_PORT":  _l("Port TCP ACE EVO (défaut 9700)"),
    "ACESERVER_DIR":    _l("Dossier d'installation ACE EVO"),
    "CONFIGS_DIR":      _l("Dossier des fichiers de configuration JSON"),
    "SERVER_NAME":            _l("Nom du serveur affiché dans la liste des serveurs ACE EVO (commun à toutes les configs)"),
    "SERVER_MAX_PLAYERS":     _l("Places d'une nouvelle configuration (1–500, défaut 8) ; ensuite, chaque configuration a son propre réglage"),
    "SERVER_TCP_PORT":        _l("Port TCP du serveur de jeu (défaut 9700) — doit correspondre aux règles firewall"),
    "SERVER_UDP_PORT":        _l("Port UDP du serveur de jeu (défaut 9700) — généralement identique au port TCP"),
    "SERVER_DRIVER_PASSWORD": _l("Mot de passe d'accès au serveur pour les pilotes. Laisser vide = accès libre depuis la liste des serveurs du jeu ; la connexion directe par IP et port demande un mot de passe."),
    "SERVER_ADMIN_PASSWORD":  _l("Mot de passe admin serveur (commandes /kick, /next, etc.) — utilisé aussi par le bot TCP"),
    "SERVER_ENTRY_LIST_PATH": _l("Chemin vers le fichier entry_list.ini (laisser vide si non utilisé)"),
    "SERVER_RESULTS_PATH":    _l("Dossier de sortie des résultats de session (laisser vide = dossier par défaut)"),
    "ACE_BOT_STEAM_ID":       _l("Steam ID 64-bit du compte bot — le bot se connecte au serveur avec ce compte. Laisser vide pour désactiver le bot."),
    "ACE_BOT_CAR_MODEL":      _l("Voiture utilisée par le bot pour rejoindre la session."),
    "ACE_BOT_IS_ADMIN":       _l("Activer les droits admin pour le bot (true/false). Le mot de passe est lu automatiquement depuis la config serveur active."),
    "ACE_BOT_NAME":           _l("Nom affiché comme expéditeur des messages du bot dans le tchat du jeu. Le bot occupe alors une place de stand (aucune voiture visible en piste). Laisser vide : le jeu affiche « LoadingPlayer »."),
    "ACE_BOT_WELCOME_DELAY":  _l("Délai en secondes entre l'arrivée d'un joueur et les messages d'accueil, le temps qu'il sorte des menus (défaut 20)."),
    "ACE_BOT_MSG_WELCOME":    _l("Message de bienvenue envoyé à chaque connexion. Variable : {name}. Laisser vide pour désactiver."),
    "ACE_BOT_MSG_DISCORD":    _l("Message Discord envoyé si DISCORD_INVITE_URL est défini. Variables : {name}, {discord_url}. Laisser vide pour désactiver."),
    "ACE_BOT_MSG_SITE":       _l("Message site envoyé si PANEL_URL est défini. Variables : {name}, {site_url}. Laisser vide pour désactiver."),
    "STEAM_USERNAME":    _l("Pré-remplit le formulaire de mise à jour. Le mot de passe est saisi au moment de la mise à jour, jamais stocké."),
    "DISCORD_WEBHOOK_URL":        _l("Webhook principal — démarrage, arrêt, crash du serveur"),
    "DISCORD_PILOTS_WEBHOOK_URL": _l("Webhook pilotes — connexions, déconnexions, changements de véhicule"),
    "DISCORD_RACE_WEBHOOK_URL":   _l("Webhook course — meilleur tour, actions admin (kick, pénalités…)"),
    "LIVE_COLLISIONS": _l("Affiche les derniers contacts (voiture, mur, objet) sur « Classement en direct ». Lance le serveur de jeu avec -log_debug gameplay (une douzaine de lignes de log par session) ; pris en compte au prochain démarrage du serveur de jeu (true/false, désactivé par défaut)."),
    "DISCORD_NOTIFY_CONTACTS": _l("Envoie sur le webhook course les contacts avec dégâts, regroupés une fois par minute. Demande « Contacts en direct » (true/false, désactivé par défaut)."),
    "DISCORD_NOTIFY_SESSION_SUMMARY": _l("Envoie sur le webhook course un récapitulatif à la fin de chaque session : podium, meilleur tour, incidents et sanctions (true/false, désactivé par défaut)."),
    "DISCORD_INVITE_URL":         _l("Lien d'invitation Discord affiché sur le panel"),
    "DISCORD_MENTION_MAIN":       _l("Mention envoyée avec les événements serveur (ex: @here ou <@&123456789>). Laisser vide pour désactiver."),
    "DISCORD_MENTION_PILOTS":     _l("Mention envoyée avec les connexions joueurs. Laisser vide pour désactiver."),
    "DISCORD_MENTION_RACE":       _l("Mention envoyée avec les événements course. Laisser vide pour désactiver."),
    "DISCORD_MSG_SERVER_START":   _l("Titre embed — Serveur démarré. Variables : {config}, {mode}, {circuit}"),
    "DISCORD_MSG_SERVER_STOP":    _l("Titre embed — Serveur arrêté. Variables : {config}"),
    "DISCORD_MSG_SERVER_CRASH":   _l("Titre embed — Plantage. Variables : {config}"),
    "DISCORD_MSG_PLAYER_JOIN":    _l("Première ligne du message — Connexion joueur. Variables : {pilot}, {name}, {num}, {car}, {steam_id}"),
    "DISCORD_MSG_PLAYER_DISCONNECT": _l("Première ligne du message — Déconnexion joueur. Variables : {pilot}, {name}, {duration}, {steam_id}"),
    "DISCORD_MSG_VEHICLE_CHANGE": _l("Première ligne du message — Changement de véhicule. Variables : {pilot}, {name}, {num}, {old_car}, {new_car}"),
    "DISCORD_MSG_BEST_LAP":       _l("Titre embed — Meilleur tour de la session. Variables : {name}, {lap}, {car}, {circuit}"),
    "DISCORD_MSG_ADMIN_ACTION":   _l("Première ligne du message — Action admin. Variables : {icon}, {action}, {target}, {admin}, {detail}"),
    "DISCORD_MSG_SESSION_SUMMARY": _l("Titre embed — Fin de session. Variables : {session}, {circuit}"),
    "MAIL_SERVER":      _l("Serveur SMTP (laisser vide pour désactiver les emails)"),
    "MAIL_PORT":        _l("Port SMTP (ex: 587 ou 465)"),
    "MAIL_USE_TLS":     _l("TLS : true ou false"),
    "MAIL_USERNAME":    _l("Identifiant SMTP"),
    "MAIL_PASSWORD":    _l("Mot de passe SMTP"),
    "MAIL_FROM":        _l("Adresse expéditeur"),
    "MAIL_ADMIN":       _l("Adresse(s) admin pour les notifications (séparées par virgule)"),
    "DEFAULT_LOCALE":   _l("Langue par défaut : fr, en, es, de, it"),
    "RP_ENABLED":       _l("Jeu de rôle (freeroam) : pages joueur et staff, missions, argent, permis ; les serveurs concernés se choisissent dans Admin → Jeu de rôle → Accès (désactivé par défaut)."),
    # RP_CURRENCY n'est plus un champ de cette page : la monnaie se règle dans Jeu de rôle → Barèmes,
    # qui l'emportait déjà (doublon du relevé de la phase 2). La variable reste lue en repli pour les
    # installations qui l'avaient renseignée (app/rp/economy.py:currency).
    "RP_REQUIRE_CONNECTED": _l("Refuse la télémétrie d'un joueur qui n'est pas vu sur le serveur (exige le bot en jeu : ACE_BOT_STEAM_ID) ; activé par défaut."),
    "RP_DISCORD_APP_ID":     _l("Identifiant de l'application Discord du jeu de rôle (commandes /rp) ; vide = pas de bot RP."),
    "RP_DISCORD_PUBLIC_KEY": _l("Clé publique de l'application Discord (vérification des commandes reçues)."),
    "RP_DISCORD_BOT_TOKEN":  _l("Jeton du bot Discord du jeu de rôle (secret, jamais réaffiché ; laisser vide pour le garder)."),
}
_SENSITIVE = {"MAIL_PASSWORD", "MAIL_USERNAME",
              "DISCORD_WEBHOOK_URL", "DISCORD_PILOTS_WEBHOOK_URL", "DISCORD_RACE_WEBHOOK_URL",
              "DISCORD_MENTION_MAIN", "DISCORD_MENTION_PILOTS", "DISCORD_MENTION_RACE",
              "RESULTS_INGEST_SECRET",
              "SERVER_DRIVER_PASSWORD", "SERVER_ADMIN_PASSWORD", "RP_DISCORD_BOT_TOKEN"}
_SKIP_IF_EMPTY = {"MAIL_PASSWORD", "RP_DISCORD_BOT_TOKEN"}
_CHECKBOXES = {"ACE_BOT_IS_ADMIN", "SESSION_COOKIE_SECURE", "MAIL_USE_TLS", "REQUIRE_EMAIL_CONFIRMATION",
               "DISCORD_NOTIFY_SESSION_SUMMARY", "LIVE_COLLISIONS", "DISCORD_NOTIFY_CONTACTS",
               "RP_ENABLED", "RP_REQUIRE_CONNECTED"}


from app import _SETTINGS_PATH, _SETTINGS_SKIP_KEYS, _SETTINGS_BOOL_KEYS, _APPCONFIG_RESERVED_KEYS, _APP_VERSION
from app.services import settings_store


def _read_env_file():
    """Lit la config depuis data/settings.json, avec fallback sur os.environ."""
    try:
        values = settings_store.read()
    except settings_store.SettingsUnreadable:
        values = {}
    all_keys = {k for _, _, keys in _ENV_SECTIONS for k in keys}
    for k in all_keys:
        if k not in values and k in os.environ:
            values[k] = os.environ[k]
    return values, str(_SETTINGS_PATH)


def _write_env_file(new_values: dict):
    """Écrit la config dans data/settings.json (merge avec l'existant), en écriture atomique
    (fichier temporaire + os.replace) pour éviter de tronquer tous les settings sur un crash
    en cours d'écriture."""
    settings_store.update({k: v for k, v in new_values.items() if k not in _SETTINGS_SKIP_KEYS})


@admin_bp.app_errorhandler(settings_store.SettingsUnreadable)
def _settings_unreadable(e):
    """Réglage refusé parce que settings.json est abîmé : on le dit, au lieu d'une page d'erreur."""
    if is_htmx():
        return _toast("error", str(e))
    flash(str(e), "error")
    return redirect(url_for("admin.settings"))


# ── Bandeau "nouveautés .env" après une mise à jour ──────────────────────────
# Ajouter une entrée ici à chaque release qui introduit une variable .env, même
# optionnelle — c'est ce qui alimente le bandeau affiché aux admins tant qu'ils
# ne l'ont pas explicitement fermé (cf. dismiss_env_notice ci-dessous).
NEW_ENV_VARS_BY_VERSION: dict[str, list[tuple[str, str]]] = {
    "2.11.0": [   # numéro confirmé par Florian le 12/12/2026
        ("MAIL_TLS_VERIFY", _l("Le certificat du serveur mail est maintenant vérifié : relais mail local avec certificat auto-signé, mettre MAIL_TLS_VERIFY=false.")),
        ("RP_ENABLED", _l("Jeu de rôle sur les serveurs freeroam (0.10) : interrupteur dans Paramètres → Notifications, désactivé par défaut.")),
        ("RP_DISCORD_APP_ID", _l("Bot Discord du jeu de rôle (commandes /rp), facultatif : Paramètres → Notifications.")),
    ],
    "2.7.0": [
        ("ACE_BOT_NAME", _l("Nom affiché comme expéditeur des messages du bot dans le tchat du jeu (sinon « LoadingPlayer ») : Paramètres → Notifications.")),
        ("ACE_BOT_WELCOME_DELAY", _l("Délai avant les messages d'accueil du bot (20 s par défaut) : Paramètres → Notifications.")),
    ],
    "2.6.0": [
        ("DISCORD_NOTIFY_CONTACTS", _l("Contacts avec dégâts sur Discord (salon course, regroupés par minute) : interrupteur dans Paramètres → Notifications, désactivé par défaut.")),
    ],
    "2.1.0": [
        ("BACKUP_AUTO", _l("Sauvegarde automatique quotidienne du panel (base, réglages, configurations), activée par défaut ; nombre conservé : BACKUP_KEEP. Voir Admin → Sauvegarde.")),
        ("AUDIT_RETENTION_DAYS", _l("Durée de conservation du journal d'audit, en jours (365 par défaut).")),
        ("RATING_ENFORCE", _l("Refus des pilotes dont le niveau ELO est sous RATING_MIN_TO_JOIN (désactivé par défaut) : se règle dans la page Accès.")),
        ("TRUSTED_PROXIES", _l("Derrière un reverse proxy (Caddy, nginx, Cloudflare) : adresse du proxy vue par le panel, pour lire l'IP réelle des visiteurs (limite de débit, anti-brute-force du login). Vide si le panel est exposé directement.")),
        ("LIVE_COLLISIONS", _l("Contacts en direct sur « Classement en direct » : interrupteur dans Paramètres → Notifications, désactivé par défaut.")),
        ("DISCORD_NOTIFY_SESSION_SUMMARY", _l("Récapitulatif Discord à la fin de chaque session (podium, meilleur tour, incidents, sanctions) : interrupteur dans Paramètres → Notifications, désactivé par défaut.")),
        ("ACCESS_CONTROL_ENABLED", _l("Contrôle d'accès au serveur de jeu (liste blanche des pilotes approuvés, bannissements, lest et restricteur par SteamID) : se règle dans la page Accès, désactivé par défaut.")),
        ("ACCESS_APPROVED_ONLY", _l("Réserve le serveur aux pilotes approuvés (page Accès, désactivé par défaut).")),
    ],
    "1.9.2": [
        ("STEAM_HOME", _l("Dossier de session Steam à monter si le panel est lancé via systemd "
                          "ou sudo sans -E (sinon ça reste vide et $HOME est utilisé, comme avant).")),
    ],
}

_LAST_SEEN_VERSION_KEY = "__last_seen_version"


def _get_last_seen_version() -> str:
    return settings_store.get(_LAST_SEEN_VERSION_KEY, "0.0.0")


def _set_last_seen_version(version: str) -> None:
    settings_store.update({_LAST_SEEN_VERSION_KEY: version})


def _version_tuple(v: str) -> tuple:
    try:
        return tuple(int(x) for x in v.strip().split("."))
    except (ValueError, AttributeError):
        return (0, 0, 0)


def get_pending_env_notices() -> list[tuple[str, str]]:
    """Variables .env introduites depuis la dernière version vue par l'admin et
    absentes de l'environnement actuel. Liste vide = rien à signaler (défaut sûr
    déjà en place, ou déjà configuré, ou déjà vu et fermé)."""
    last_seen = _version_tuple(_get_last_seen_version())
    current   = _version_tuple(_APP_VERSION)
    notices: list[tuple[str, str]] = []
    for version, entries in NEW_ENV_VARS_BY_VERSION.items():
        if last_seen < _version_tuple(version) <= current:
            for key, desc in entries:
                if not os.environ.get(key, "").strip():
                    notices.append((key, desc))
    return notices


@admin_bp.route("/settings/dismiss-env-notice", methods=["POST"])
@_admin_required
def dismiss_env_notice():
    _set_last_seen_version(_APP_VERSION)
    # 200 (pas 204) : htmx ne swap jamais le contenu sur un 204, or on veut bien
    # que le hx-swap="outerHTML" fasse disparaître le bandeau.
    return "", 200


_DISMISSED_ENV_DRIFT_KEY = "__dismissed_env_drift"


def _get_dismissed_env_drift() -> dict:
    """Clés .env dont la dérive a déjà été vue et ignorée par l'admin, avec la
    valeur .env exacte à laquelle correspond ce "vu" — si .env change encore
    ensuite, c'est une nouvelle dérive et elle réapparaît normalement."""
    return settings_store.get(_DISMISSED_ENV_DRIFT_KEY, {})


def _set_dismissed_env_drift(dismissed: dict) -> None:
    settings_store.update({_DISMISSED_ENV_DRIFT_KEY: dismissed})


def get_env_settings_drift() -> list[tuple[str, str]]:
    """Variables dont la valeur .env actuelle diffère de settings.json — donc
    ignorée. Piège classique : éditer .env après la 1re installation n'a plus
    aucun effet une fois settings.json créé (seule la page Paramètres compte).

    Recalculé à chaque appel (contrairement à _ENV_SETTINGS_DRIFT, un instantané
    pris une seule fois au démarrage) : sinon le bandeau reste affiché après
    correction du .env ou sauvegarde depuis Paramètres, tant que le panel n'a
    pas été redémarré — source de confusion confirmée en usage réel.

    Exclut les dérives déjà ignorées explicitement par l'admin pour la valeur
    .env exacte actuelle (cf. dismiss_env_drift) — utile pour un cas comme
    PANEL_TITLE, volontairement différent entre .env et Paramètres."""
    from dotenv import dotenv_values, find_dotenv
    env_file_values = dotenv_values(find_dotenv())
    if not env_file_values:
        return []
    current   = _read_env_file()[0]
    dismissed = _get_dismissed_env_drift()
    drift = []
    for k, env_val in env_file_values.items():
        if not env_val or k in _SETTINGS_SKIP_KEYS or k not in current:
            continue
        if str(current[k]) == str(env_val):
            continue
        if dismissed.get(k) == env_val:
            continue
        drift.append((k, _ENV_DESCS.get(k, "")))
    return drift


@admin_bp.route("/settings/dismiss-env-drift", methods=["POST"])
@_admin_required
def dismiss_env_drift():
    from dotenv import dotenv_values, find_dotenv
    env_file_values = dotenv_values(find_dotenv())
    dismissed = _get_dismissed_env_drift()
    for k, _desc in get_env_settings_drift():
        if k in env_file_values:
            dismissed[k] = env_file_values[k]
    _set_dismissed_env_drift(dismissed)
    # 200 (pas 204) : htmx ne swap jamais le contenu sur un 204, or on veut bien
    # que le hx-swap="outerHTML" fasse disparaître le bandeau.
    return "", 200


# Comment présenter chaque réglage : case à cocher, nombre, liste de choix, valeur par défaut.
# Tout le reste est un champ texte (ou un mot de passe si la clé est sensible).
_CHAMP_OPTIONS = {
    **{k: {"type": "bool"} for k in _CHECKBOXES},
    **{k: {"type": "bool"} for k in ("ACCESS_CONTROL_ENABLED", "ACCESS_APPROVED_ONLY",
                                      "RATING_ENFORCE", "BACKUP_AUTO")},
    "SESSION_COOKIE_SECURE":  {"type": "bool", "defaut": "true"},
    "MAIL_USE_TLS":           {"type": "bool", "defaut": "true"},
    "RP_REQUIRE_CONNECTED":   {"type": "bool", "defaut": "true"},
    "LAP_HISTORY_RETENTION_MONTHS": {"type": "number", "min": 1, "defaut": "6"},
    "MAIL_PORT":              {"type": "number", "min": 1},
    "ACE_BOT_WELCOME_DELAY":  {"type": "number", "min": 0},
    "RATING_MIN_TO_JOIN":     {"type": "number", "min": 0},
    "RATING_MIN_RACES":       {"type": "number", "min": 0},
    "BACKUP_KEEP":            {"type": "number", "min": 1},
    "AUDIT_RETENTION_DAYS":   {"type": "number", "min": 1},
    "SERVER_MAX_PLAYERS":     {"type": "number", "min": 1},
    "registration_grace_s":   {"type": "number", "min": 0},
    "DEFAULT_LOCALE": {"choix": [("fr", "Français"), ("en", "English"), ("es", "Español"),
                                 ("de", "Deutsch"), ("it", "Italiano")]},
}
# Réglages présentés par une case à cocher : le formulaire envoie « false » (champ caché) et
# « true » (la case). _CHECKBOXES ne couvre que la page Paramètres d'origine ; celui-ci couvre
# aussi les réglages des pages Accès et Sauvegarde, devenus des champs comme les autres.
_BOOLEENS = frozenset(k for k, o in _CHAMP_OPTIONS.items() if o.get("type") == "bool")


# Les écrans de la maquette validée (settings_map) remplacent les anciens onglets. Les anciens noms
# restent acceptés : des liens, des favoris et des pages du panneau les utilisent encore.
_ECRAN_PAR_ONGLET = {
    "panel": "app", "locale": "app", "media": "app", "security": "sec",
    "accounts": "sec", "users": "sec", "events": "sec", "live": "sec",
    "server": "srv", "gameconfig": "srv", "conteneur": "srv",
    "notifications": "dis", "discord": "dis", "mail": "mail", "bot": "bot",
}


@admin_bp.route("/settings", methods=["GET", "POST"])
@_admin_required
@_superadmin_required
def settings():
    env_values, env_path = _read_env_file()
    saved = False
    tab = request.args.get("tab", "panel")
    ecran = _ECRAN_PAR_ONGLET.get(tab, tab)
    sid = session.get("current_server_id", 1)
    current_srv = db.session.get(Server, sid) or Server.query.order_by(Server.id).first()

    if request.method == "POST":
        tab = request.form.get("_tab", "panel")

        # ── Sauvegarde des champs par-serveur (DB) ───────────────────────────
        if request.form.get("_server_form") == "db" and current_srv:
            from app.services.server_config import save_server_form
            _errors = save_server_form(current_srv, request.form)
            _port_errors = []
            for _err in _errors:
                if _err["type"] == "invalid_range":
                    _msg = _("Port invalide (1024–65535).")
                else:
                    _msg = _("Le port %(port)d est déjà utilisé par '%(name)s'.",
                             port=_err["port"], name=_err["name"])
                flash(_msg, "error")
                _port_errors.append(_msg)
            if is_htmx():
                if _port_errors:
                    return _toast("error", " — ".join(_port_errors))
                return _toast("success", _("Paramètres du serveur sauvegardés."))
            flash(_("Paramètres du serveur sauvegardés."), "success")
            return redirect(url_for("admin.settings", tab=tab))

        # ── Sauvegarde des variables d'environnement globales ─────────────────
        new_vals = {}
        for _sec_id, _sec_label, keys in _ENV_SECTIONS:
            for k in keys:
                if k in _CHECKBOXES:
                    # Chaque case est doublée d'un champ caché « false » : absente du formulaire, elle
                    # appartient à un autre (un onglet en contient plusieurs) et garde sa valeur. Avant,
                    # enregistrer Discord décochait le TLS des mails, le RP et le résumé de session.
                    if k not in request.form:
                        continue
                    new_vals[k] = "true" if "true" in request.form.getlist(k) else "false"
                else:
                    val = request.form.get(k)
                    if val is not None:
                        stripped = val.strip()
                        if stripped == "" and k in _SKIP_IF_EMPTY:
                            pass  # mot de passe laissé vide → conserver la valeur actuelle
                        else:
                            new_vals[k] = stripped
        _changed = [_k for _k, _v in new_vals.items() if os.environ.get(_k, "") != _v]
        with _env_write_lock:
            _write_env_file(new_vals)
            env_values.update(new_vals)
            # Applique immédiatement sans redémarrage (sauf clés structurelles, ex. SECRET_KEY :
            # les changer à chaud invaliderait/casserait les sessions en cours — nécessitent un redémarrage)
            for _k, _v in new_vals.items():
                if _k in _SETTINGS_SKIP_KEYS:
                    continue
                os.environ[_k] = _v
                if _k not in _APPCONFIG_RESERVED_KEYS:
                    current_app.config[_k] = (_v.lower() == "true") if _k in _SETTINGS_BOOL_KEYS else _v
        _audit.record("settings.save", target=tab, detail={"changed": _changed})
        if any(_k.startswith("ACE_BOT_") or _k in ("DISCORD_INVITE_URL", "PANEL_URL") for _k in _changed):
            from app.services import ace_tcp_client
            ace_tcp_client.apply_bot_settings(current_app.config)   # sans redémarrer le panel
        if any(_k.startswith("MAIL_") or _k in ("PANEL_URL", "PANEL_TITLE", "PANEL_LOGO_IMG") for _k in _changed):
            mailer.init(current_app.config)                         # idem pour les mails
        if is_htmx():
            return _toast("success", _("Paramètres sauvegardés"))
        flash(_("Paramètres sauvegardés"), "success")
        saved = True
        return redirect(url_for("admin.settings", tab=tab))

    try:
        settings_store.read()
    except settings_store.SettingsUnreadable as e:
        flash(str(e), "error")

    media_banners = []
    media_dir = Path(__file__).parent.parent.parent / "media" / "banner"
    if media_dir.exists():
        media_banners = [f.name for f in sorted(media_dir.iterdir())
                         if f.suffix.lower() in {".jpg", ".jpeg", ".png", ".gif", ".webp"}]
    drivers_list   = Driver.query.order_by(Driver.created_at.desc()).limit(8).all() if tab == "users" else []
    admin_accounts = AdminAccount.query.order_by(AdminAccount.role.desc(), AdminAccount.username).all()
    if tab in ("accounts", "users", "events", "live"):
        _promoted_usernames = {a.username for a in admin_accounts}
        pilot_accounts = (Driver.query.filter_by(status=DriverStatus.APPROVED)
                          .filter(~Driver.ingame_name.in_(_promoted_usernames))
                          .order_by(Driver.ingame_name).all())
    else:
        pilot_accounts = []
    try:
        bot_cars = sorted(load_cars(), key=lambda c: c["display_name"])
    except Exception:
        bot_cars = []
    try:
        bot_admin_password_set = bool(os.environ.get("SERVER_ADMIN_PASSWORD", "").strip())
    except Exception:
        bot_admin_password_set = False

    mail_cfg = {k: v for k, v in mailer._cfg.items() if k != "password"}
    from app.services import server_settings, settings_map
    return render_template("settings.html",
                           ecran=ecran,
                           espaces=settings_map.espaces(),
                           champ_options=_CHAMP_OPTIONS,
                           reglages_env=[r for r in settings_map.reglages("env") if r["lecture_seule"]],
                           noms_clairs={r["cle"]: r["nom"] for r in settings_map.reglages()},
                           avances={r["cle"] for r in settings_map.reglages() if r["avance"]},
                           ps_keys=server_settings.PER_SERVER_KEYS,
                           ps_values=server_settings.resolved(sid),
                           ps_stored=server_settings.stored(sid),
                           tous_les_serveurs=Server.query.order_by(Server.sort_order, Server.id).all(),
                           env_values=env_values,
                           env_sections=_ENV_SECTIONS,
                           env_descs=_ENV_DESCS,
                           sensitive=_SENSITIVE,
                           skip_if_empty=_SKIP_IF_EMPTY,
                           env_path=env_path,
                           tab=tab,
                           saved=saved,
                           media_banners=media_banners,
                           drivers_list=drivers_list,
                           admin_accounts=admin_accounts,
                           pilot_accounts=pilot_accounts,
                           bot_cars=bot_cars,
                           bot_admin_password_set=bot_admin_password_set,
                           current_srv=current_srv,
                           server_status=get_status(sid),
                           mail_cfg=mail_cfg,
                           mail_preview_types=mailer.PREVIEW_TYPES)


@admin_bp.route("/settings/propager", methods=["POST"])
@_admin_required
@_superadmin_required
def propagate_server_settings():
    """« Propager » : recopie un ou plusieurs réglages d'un serveur vers d'autres serveurs.

    Le modèle est « par serveur par défaut, propagation explicite » (14/12/2026) : rien ne se
    partage tout seul, c'est ce bouton qui aligne les serveurs quand on le veut.
    ``keys`` vide = tous les réglages par serveur de la source."""
    from app.services import server_settings
    try:
        source_id = int(request.form.get("source_id", "0"))
    except ValueError:
        source_id = 0
    keys = [k for k in request.form.getlist("keys") if k in server_settings.PER_SERVER_KEYS] or None
    if request.form.getlist("keys") and keys is None:
        return _toast("error", _("Réglage inconnu.")), 400

    ids_connus = {s.id for s in Server.query.all()}
    try:
        targets = {int(t) for t in request.form.getlist("targets")}
    except ValueError:
        return _toast("error", _("Serveur cible invalide.")), 400
    if source_id not in ids_connus:
        return _toast("error", _("Serveur source introuvable.")), 400
    inconnus = targets - ids_connus
    if inconnus or not targets:
        return _toast("error", _("Choisissez au moins un serveur existant.")), 400

    touches = server_settings.propagate(source_id, targets, keys)
    db.session.commit()
    _audit.record("settings.propagate", target=str(source_id),
                  detail={"targets": sorted(targets), "keys": keys or "tous"})
    # Le serveur de jeu ne relit ces réglages qu'au démarrage DEPUIS LE PANEL : un « docker restart »
    # à la main repart avec les anciens (todo #6913).
    msg = _("%(n)d serveur(s) alignés. Chacun les prendra à son prochain démarrage depuis le panel.",
            n=touches)
    if is_htmx():
        return _toast("success", msg)
    flash(msg, "success")
    return redirect(url_for("admin.settings", tab=request.form.get("_tab", "server")))


def _validate_image_upload(allowed_exts=None, field="file"):
    """Valide un upload image : taille, extension, signature magic bytes.
    Retourne (file_object, ext) si valide, ou (None, response_json) si invalide.
    """
    if allowed_exts is None:
        allowed_exts = {".jpg", ".jpeg", ".png", ".webp"}
    f = request.files.get(field)
    if not f or not f.filename:
        return None, (jsonify({"ok": False, "error": _("Aucun fichier fourni")}), 400)
    # La taille du champ `field` seul, pas request.content_length : ce dernier est
    # celui de TOUTE la requête, et vaut plusieurs centaines de Mo quand ce champ
    # cohabite avec un gros fichier (ex: cover jointe à l'upload d'un .kspkg),
    # ce qui déclenchait un faux 413 même pour une image de quelques Ko.
    f.stream.seek(0, 2)
    size = f.stream.tell()
    f.stream.seek(0)
    if size > 5 * 1024 * 1024:
        return None, (jsonify({"ok": False, "error": _("Fichier trop volumineux (max 5 Mo)")}), 413)
    ext = Path(f.filename).suffix.lower()
    if ext not in allowed_exts:
        return None, (jsonify({"ok": False, "error": _("Type non autorisé")}), 400)
    sigs = {
        ".jpg":  [b"\xff\xd8\xff"],
        ".jpeg": [b"\xff\xd8\xff"],
        ".png":  [b"\x89PNG\r\n\x1a\n"],
        ".gif":  [b"GIF87a", b"GIF89a"],
        ".webp": [b"RIFF"],
    }
    header = f.stream.read(16)
    f.stream.seek(0)
    if not any(header.startswith(s) for s in sigs.get(ext, [])):
        return None, (jsonify({"ok": False, "error": _("Signature de fichier invalide")}), 400)
    return f, ext


@admin_bp.route("/settings/upload-media", methods=["POST"])
@_admin_required
@_superadmin_required_json
def upload_media():
    f, err = _validate_image_upload(allowed_exts={".jpg", ".jpeg", ".png", ".gif", ".webp"})
    if f is None:
        return err
    ext = Path(f.filename).suffix.lower()
    safe_stem = re.sub(r"[^a-zA-Z0-9_-]", "_", Path(f.filename).stem)[:40].strip("_")
    safe_name = f"{uuid.uuid4().hex}_{safe_stem or 'banner'}{ext}"
    dest = Path(__file__).parent.parent.parent / "media" / "banner" / safe_name
    dest.parent.mkdir(parents=True, exist_ok=True)
    f.save(str(dest))
    return jsonify({"ok": True, "filename": safe_name})


# ── Gestion des comptes administrateurs ──────────────────────────────────────

@admin_bp.route("/accounts/create", methods=["POST"])
@_admin_required
@_superadmin_required_json
def account_create():
    username     = request.form.get("username", "").strip()
    display_name = request.form.get("display_name", "").strip()
    password     = request.form.get("password", "")
    role         = request.form.get("role", "admin")
    if not username or not password:
        flash(_("Identifiant et mot de passe requis."), "error")
        return redirect(url_for("admin.settings", tab="accounts"))
    if role not in ("admin", "superadmin"):
        role = "admin"
    if AdminAccount.nom_pris(username):
        flash(_("Cet identifiant est déjà utilisé."), "error")
        return redirect(url_for("admin.settings", tab="accounts"))
    if errors := _validate_password(password):
        for e in errors:
            flash(e, "error")
        return redirect(url_for("admin.settings", tab="accounts"))
    acc = AdminAccount(username=username, display_name=display_name, role=role)
    acc.set_password(password)
    db.session.add(acc)
    db.session.commit()
    flash(_("Compte créé avec succès."), "success")
    return redirect(url_for("admin.settings", tab="accounts"))


@admin_bp.route("/accounts/<int:account_id>/edit", methods=["POST"])
@_admin_required
@_superadmin_required_json
def account_edit(account_id):
    acc = db.session.get(AdminAccount, account_id)
    if not acc:
        flash(_("Compte introuvable."), "error")
        return redirect(url_for("admin.settings", tab="accounts"))
    new_username = request.form.get("username", "").strip()
    display_name = request.form.get("display_name", "").strip()
    role         = request.form.get("role", acc.role)
    password     = request.form.get("password", "").strip()
    if password and (errors := _validate_password(password)):
        for e in errors:
            flash(e, "error")
        return redirect(url_for("admin.settings", tab="accounts"))
    if role not in ("admin", "superadmin"):
        role = acc.role
    if acc.role == "superadmin" and role != "superadmin":
        remaining = AdminAccount.query.filter_by(role="superadmin", is_active=True).count()
        if remaining <= 1:
            flash(_("Impossible : il doit rester au moins un superadmin actif."), "error")
            return redirect(url_for("admin.settings", tab="accounts"))
    if new_username and new_username != acc.username:
        if AdminAccount.nom_pris(new_username, sauf_id=acc.id):
            flash(_("Cet identifiant est déjà utilisé."), "error")
            return redirect(url_for("admin.settings", tab="accounts"))
        acc.username = new_username
    acc.display_name = display_name
    acc.role = role
    if password:
        acc.set_password(password)   # change le jeton de session : ses sessions ouvertes tombent
        premier_acces.oublier(acc.username)
    db.session.commit()
    if password and acc is current_user._get_current_object():
        login_user(acc)              # son propre mot de passe : on garde la session en cours
    flash(_("Compte mis à jour."), "success")
    return redirect(url_for("admin.settings", tab="accounts"))


@admin_bp.route("/accounts/<int:account_id>/toggle", methods=["POST"])
@_admin_required
@_superadmin_required_json
def account_toggle(account_id):
    acc = db.session.get(AdminAccount, account_id)
    if not acc:
        return jsonify({"ok": False, "error": _("Compte introuvable")}), 404
    if acc.is_active and acc.role == "superadmin":
        remaining = AdminAccount.query.filter_by(role="superadmin", is_active=True).count()
        if remaining <= 1:
            return jsonify({"ok": False, "error": _("Dernier superadmin actif — impossible de désactiver")}), 400
    if current_user.is_admin and current_user.id == acc.id:
        return jsonify({"ok": False, "error": _("Impossible de vous désactiver vous-même")}), 400
    acc.is_active = not acc.is_active
    db.session.commit()
    return jsonify({"ok": True, "active": acc.is_active})


@admin_bp.route("/accounts/role", methods=["POST"])
@_admin_required
@_superadmin_required_json
def account_role_change():
    """Un seul point d'entrée pour le sélecteur de rôle unifié (Pilote/Admin/
    Super Admin) de l'onglet Comptes : rétrograder un admin vers pilote
    (= supprimer son AdminAccount, son compte pilote existant n'est jamais
    touché), changer admin <-> superadmin, ou promouvoir un pilote (nécessite
    un mot de passe, car un AdminAccount doit en avoir un)."""
    kind = request.form.get("kind")
    new_role = request.form.get("new_role")
    if new_role not in ("pilote", "admin", "superadmin"):
        return jsonify({"ok": False, "error": _("Rôle invalide")}), 400

    if kind == "admin":
        account_id = request.form.get("id", type=int)
        acc = db.session.get(AdminAccount, account_id)
        if not acc:
            return jsonify({"ok": False, "error": _("Compte introuvable")}), 404
        if new_role == "pilote":
            if current_user.is_admin and current_user.id == acc.id:
                return jsonify({"ok": False, "error": _("Impossible de supprimer votre propre compte.")}), 400
            if acc.role == "superadmin":
                remaining = AdminAccount.query.filter_by(role="superadmin", is_active=True).count()
                if remaining <= 1:
                    return jsonify({"ok": False, "error": _("Impossible : il doit rester au moins un superadmin.")}), 400
            db.session.delete(acc)
            db.session.commit()
            return jsonify({"ok": True})
        if acc.role == "superadmin" and new_role != "superadmin":
            remaining = AdminAccount.query.filter_by(role="superadmin", is_active=True).count()
            if remaining <= 1:
                return jsonify({"ok": False, "error": _("Impossible : il doit rester au moins un superadmin actif.")}), 400
        acc.role = new_role
        db.session.commit()
        return jsonify({"ok": True})

    if kind == "pilot":
        driver_id = request.form.get("id", type=int)
        driver = db.session.get(Driver, driver_id)
        if not driver:
            return jsonify({"ok": False, "error": _("Pilote introuvable")}), 404
        if new_role == "pilote":
            return jsonify({"ok": True})
        username = driver.ingame_name
        if AdminAccount.nom_pris(username):
            return jsonify({"ok": False, "error": _("Cet identifiant est déjà utilisé par un compte admin — renomme le pilote ou l'admin existant.")}), 400
        acc = AdminAccount(username=username, display_name=driver.ingame_name, role=new_role)
        # Même format de hash (werkzeug) pour Driver et AdminAccount : on réutilise
        # le mot de passe pilote existant, pas besoin d'en redemander un. Le Steam ID
        # confirmé est aussi repris (deux champs distincts entre les deux tables).
        acc._pw_hash = driver._pw_hash
        acc.email = driver.email
        acc.steam_id = driver.steam_id
        acc.steam_id_confirmed_at = driver.steam_id_confirmed_at
        db.session.add(acc)
        db.session.commit()
        return jsonify({"ok": True})

    return jsonify({"ok": False, "error": _("Requête invalide")}), 400


# ── Mon compte (self-service admin/superadmin : email + Steam) ───────────────

@admin_bp.route("/mon-compte")
@_admin_required
def my_account():
    from app.services import totp
    setup_secret = session.get("totp_setup")
    setup_uri = ""
    if setup_secret:
        setup_uri = totp.otpauth_uri(setup_secret, current_user.username,
                                     current_app.config.get("PANEL_TITLE") or "EVO Panel")
    return render_template("my_account.html", totp_setup_secret=setup_secret, totp_setup_uri=setup_uri,
                           totp_new_codes=session.pop("totp_new_codes", None),
                           totp_recovery_left=totp.recovery_left(current_user.totp_recovery or ""))


def _check_password_and_code(password: str, code: str) -> bool:
    """Confirmation d'une action sensible : mot de passe actuel ET code (TOTP ou secours)."""
    from app.services import totp
    if not current_user.check_password(password or ""):
        return False
    if current_user.totp_enabled:
        step = totp.verify(current_user.totp_secret or "", code, current_user.totp_last_step or 0)
        if step is not None:
            current_user.totp_last_step = step
            return True
        remaining = totp.consume_recovery(current_user.totp_recovery or "", code, current_app.config["SECRET_KEY"])
        if remaining is not None:
            current_user.totp_recovery = remaining
            return True
        return False
    return True


@admin_bp.route("/mon-compte/2fa/setup", methods=["POST"])
@_admin_required
def my_account_2fa_setup():
    from app.services import totp
    if current_user.totp_enabled:
        return redirect(url_for("admin.my_account"))
    session["totp_setup"] = totp.new_secret()
    return redirect(url_for("admin.my_account"))


@admin_bp.route("/mon-compte/2fa/enable", methods=["POST"])
@_admin_required
def my_account_2fa_enable():
    from app.services import totp
    secret = session.get("totp_setup")
    if not secret or current_user.totp_enabled:
        return redirect(url_for("admin.my_account"))
    step = totp.verify(secret, request.form.get("code", ""))
    if step is None:
        flash(_("Code incorrect : vérifiez l'heure de votre téléphone et réessayez."), "error")
        return redirect(url_for("admin.my_account"))
    shown, stored = totp.new_recovery_codes(current_app.config["SECRET_KEY"])
    current_user.totp_secret = secret
    current_user.totp_enabled = True
    current_user.totp_recovery = stored
    current_user.totp_last_step = step
    db.session.commit()
    session.pop("totp_setup", None)
    session["totp_new_codes"] = shown
    _audit.record("2fa.enable", target=current_user.username)
    flash(_("Authentification à deux facteurs activée."), "success")
    return redirect(url_for("admin.my_account"))


@admin_bp.route("/mon-compte/2fa/disable", methods=["POST"])
@_admin_required
def my_account_2fa_disable():
    if not current_user.totp_enabled:
        return redirect(url_for("admin.my_account"))
    if not _check_password_and_code(request.form.get("password", ""), request.form.get("code", "")):
        _audit.record("2fa.disable", target=current_user.username, ok=False)
        db.session.rollback()
        flash(_("Mot de passe ou code incorrect."), "error")
        return redirect(url_for("admin.my_account"))
    current_user.totp_enabled = False
    current_user.totp_secret = None
    current_user.totp_recovery = None
    current_user.totp_last_step = 0
    db.session.commit()
    _audit.record("2fa.disable", target=current_user.username)
    flash(_("Authentification à deux facteurs désactivée."), "success")
    return redirect(url_for("admin.my_account"))


@admin_bp.route("/mon-compte/2fa/recovery", methods=["POST"])
@_admin_required
def my_account_2fa_recovery():
    from app.services import totp
    if not current_user.totp_enabled:
        return redirect(url_for("admin.my_account"))
    if not _check_password_and_code(request.form.get("password", ""), request.form.get("code", "")):
        _audit.record("2fa.recovery_regenerate", target=current_user.username, ok=False)
        db.session.rollback()
        flash(_("Mot de passe ou code incorrect."), "error")
        return redirect(url_for("admin.my_account"))
    shown, stored = totp.new_recovery_codes(current_app.config["SECRET_KEY"])
    current_user.totp_recovery = stored
    db.session.commit()
    session["totp_new_codes"] = shown
    _audit.record("2fa.recovery_regenerate", target=current_user.username)
    return redirect(url_for("admin.my_account"))


@admin_bp.route("/accounts/<int:account_id>/2fa-reset", methods=["POST"])
@_admin_required
@_superadmin_required
def account_2fa_reset(account_id):
    """Un super-admin désactive le 2FA d'un compte (appareil perdu, codes de secours épuisés)."""
    acc = db.session.get(AdminAccount, account_id)
    if acc is None:
        return redirect(url_for("admin.settings", tab="accounts"))
    acc.totp_enabled = False
    acc.totp_secret = None
    acc.totp_recovery = None
    acc.totp_last_step = 0
    acc.rotate_session()   # appareil perdu : les sessions ouvertes du compte tombent aussi
    db.session.commit()
    _audit.record("2fa.reset_by_superadmin", target=acc.username)
    flash(_("Authentification à deux facteurs désactivée pour %(u)s.", u=acc.username), "success")
    return redirect(url_for("admin.settings", tab="accounts"))


@admin_bp.route("/mon-compte/email", methods=["POST"])
@_admin_required
def my_account_email():
    email = request.form.get("email", "").strip().lower()
    if email:
        conflict = AdminAccount.query.filter(
            AdminAccount.email == email, AdminAccount.id != current_user.id
        ).first()
        if conflict:
            flash(_("Cet email est déjà utilisé."), "error")
            return redirect(url_for("admin.my_account"))
    current_user.email = email or None
    db.session.commit()
    flash(_("Email mis à jour."), "success")
    return redirect(url_for("admin.my_account"))


# ── Sélection du serveur actif ────────────────────────────────────────────────

@admin_bp.route("/server/select/<int:server_id>", methods=["POST"])
@_admin_required
def select_server(server_id):
    srv = db.session.get(Server, server_id)
    if srv and srv.is_enabled:
        session["current_server_id"] = server_id
    return redirect(url_for("admin.server"))


# ── Gestion des serveurs (superadmin) ─────────────────────────────────────────

@admin_bp.route("/servers")
@_admin_required
@_superadmin_required
def servers_list():
    servers = Server.query.order_by(Server.sort_order, Server.id).all()
    statuses = {}
    for srv in servers:
        try:
            statuses[srv.id] = get_status(srv.id)
        except Exception:
            statuses[srv.id] = {"running": False}
    # Ports proposés pour un nouveau serveur : les suivants des ports déjà pris
    # (le serveur 1 utilise 9700 et 8081, d'où ces planchers).
    next_tcp  = max([s.tcp_port or 0 for s in servers] + [9700]) + 1
    next_http = max([s.http_port or 0 for s in servers] + [8081]) + 1
    return render_template("servers.html", servers=servers, statuses=statuses,
                           next_tcp=next_tcp, next_http=next_http)


@admin_bp.route("/servers/create", methods=["POST"])
@_admin_required
@_superadmin_required
def server_create():
    from app.services.server_docker import resolve_new_server, create_server_container
    resolved = resolve_new_server(
        request.form.get("name", ""),
        request.form.get("tcp_port"),
        request.form.get("http_port"),
    )
    if not resolved["ok"]:
        _err = resolved["error"]
        if _err == "name_required":
            _msg = _("Le nom est requis.")
        elif _err == "invalid_port":
            _msg = _("Port invalide (1024–65535).")
        elif _err == "port_conflict":
            _msg = _("Le port %(port)d est déjà utilisé par un autre serveur.", port=resolved.get("port"))
        else:  # container_exists
            _msg = _("Un container Docker nommé '%(name)s' existe déjà.", name=resolved.get("container_name"))
        return flash_or_toast("error", _msg, "admin.servers_list")

    # Crée l'entrée en DB
    srv = Server(
        id             = Server.next_id(),
        name           = resolved["name"],
        slug           = resolved["slug"],
        tcp_port       = resolved["tcp_port"],
        udp_port       = resolved["udp_port"],
        http_port      = resolved["http_port"],
        container_name = resolved["container_name"],
        active_config  = "default.json",
        is_enabled     = True,
        sort_order     = Server.query.count(),
    )
    db.session.add(srv)
    db.session.flush()  # obtient srv.id avant le commit

    # Crée le container Docker
    result = create_server_container(srv)
    if not result["ok"]:
        db.session.rollback()
        return flash_or_toast("error",
            _("Erreur lors de la création du container : %(err)s", err=result["error"]),
            "admin.servers_list")

    db.session.commit()

    from app.services.server_docker import sync_compose_override
    sync_compose_override()

    _register_server(srv)

    if is_htmx():
        return htmx_redirect(url_for("admin.servers_list"))
    flash(_("Serveur '%(name)s' créé avec succès.", name=resolved["name"]), "success")
    return redirect(url_for("admin.servers_list"))


def _register_server(srv):
    """Serveur créé ou réactivé : surveillance et bot, comme au démarrage du panel (qui n'enregistre que
    les serveurs activés)."""
    from app.services.process_manager import init_watchdog
    init_watchdog(
        current_app.config["ACESERVER_EXE_PATH"],
        server_id      = srv.id,
        container_name = srv.container_name,
        http_host      = srv.container_name,
    )
    from app.services import ace_tcp_client
    ace_tcp_client.start_for_server(srv, current_app.config)


@admin_bp.route("/servers/<int:server_id>/toggle", methods=["POST"])
@_admin_required
@_superadmin_required
def server_toggle(server_id):
    if server_id == 1:
        return flash_or_toast("error", _("Le serveur principal ne peut pas être désactivé."), "admin.servers_list")
    srv = db.session.get(Server, server_id)
    if not srv:
        return flash_or_toast("error", _("Serveur introuvable."), "admin.servers_list")
    srv.is_enabled = not srv.is_enabled
    db.session.commit()
    if srv.is_enabled:
        _register_server(srv)
    msg = _("Serveur '%(name)s' activé.", name=srv.name) if srv.is_enabled else _("Serveur '%(name)s' désactivé.", name=srv.name)
    if is_htmx():
        try:
            st = get_status(srv.id)
        except Exception:
            st = {"running": False}
        return render_template("_partials/server_row.html", srv=srv, st=st,
                               toast_msg=msg, toast_type="success")
    flash(msg, "success")
    return redirect(url_for("admin.servers_list"))


@admin_bp.route("/servers/<int:server_id>/local", methods=["POST"])
@_admin_required
@_superadmin_required
def server_local(server_id):
    """Serveur local (lanceur Kunos 0.10) : -no_lobby au prochain démarrage, hors liste publique."""
    srv = db.session.get(Server, server_id)
    if not srv:
        return flash_or_toast("error", _("Serveur introuvable."), "admin.servers_list")
    srv.local_server = request.form.get("local") == "1"
    db.session.commit()
    msg = (_("Serveur local : hors liste publique au prochain démarrage (connexion directe seulement).")
           if srv.local_server else _("Serveur visible dans la liste publique au prochain démarrage."))
    if is_htmx():
        try:
            st = get_status(srv.id)
        except Exception:
            st = {"running": False}
        return render_template("_partials/server_row.html", srv=srv, st=st,
                               toast_msg=msg, toast_type="success")
    flash(msg, "success")
    return redirect(url_for("admin.servers_list"))


@admin_bp.route("/servers/<int:server_id>/registration", methods=["POST"])
@_admin_required
@_superadmin_required
def server_registration(server_id):
    """Serveur réservé aux pilotes inscrits (registration_guard)."""
    srv = db.session.get(Server, server_id)
    if not srv:
        return flash_or_toast("error", _("Serveur introuvable."), "admin.servers_list")
    srv.registration_required = request.form.get("required") == "1"
    try:
        srv.registration_grace_s = max(30, min(3600, int(request.form.get("grace_s") or 180)))
    except ValueError:
        srv.registration_grace_s = 180
    db.session.commit()
    msg = (_("Serveur réservé aux inscrits : expulsion après %(s)d s.", s=srv.registration_grace_s)
           if srv.registration_required else _("Serveur ouvert à tous."))
    if is_htmx():
        try:
            st = get_status(srv.id)
        except Exception:
            st = {"running": False}
        return render_template("_partials/server_row.html", srv=srv, st=st, toast_msg=msg, toast_type="success")
    flash(msg, "success")
    return redirect(url_for("admin.servers_list"))


@admin_bp.route("/servers/<int:server_id>/rename", methods=["POST"])
@_admin_required
@_superadmin_required
def server_rename(server_id):
    srv = db.session.get(Server, server_id)
    if not srv:
        return flash_or_toast("error", _("Serveur introuvable."), "admin.servers_list")
    name = (request.form.get("name") or "").strip()
    if not name:
        return flash_or_toast("error", _("Le nom est requis."), "admin.servers_list")

    srv.name = name
    db.session.commit()

    # Répercute immédiatement le nom dans les notifications Discord si le serveur
    # tourne déjà — sinon il ne serait mis à jour qu'au prochain démarrage (voir
    # ace_tcp_client.start()).
    from app.services import ace_tcp_client
    ace_tcp_client.update_server_name(server_id, name)

    msg = _("Serveur renommé en '%(name)s'. Le nom affiché dans le navigateur de "
             "serveurs du jeu ne sera mis à jour qu'au prochain redémarrage.", name=name)
    if is_htmx():
        try:
            st = get_status(srv.id)
        except Exception:
            st = {"running": False}
        return render_template("_partials/server_row.html", srv=srv, st=st,
                               toast_msg=msg, toast_type="success")
    flash(msg, "success")
    return redirect(url_for("admin.servers_list"))


@admin_bp.route("/servers/<int:server_id>/delete", methods=["POST"])
@_admin_required
@_superadmin_required
def server_delete(server_id):
    if server_id == 1:
        return flash_or_toast("error", _("Le serveur principal ne peut pas être supprimé."), "admin.servers_list")
    srv = db.session.get(Server, server_id)
    if not srv:
        return flash_or_toast("error", _("Serveur introuvable."), "admin.servers_list")

    # Stoppe les threads background du serveur (bot TCP + watchdog) avant suppression
    from app.services import ace_tcp_client, process_manager
    ace_tcp_client.stop(server_id)
    process_manager.stop_watchdog(server_id)

    # Arrête et supprime le container Docker
    from app.services.server_docker import remove_server_container, sync_compose_override
    remove_server_container(srv.container_name)

    # Supprime le dossier de configs déployées et la file de roulement de ce serveur
    delete_server_runtime_dir(server_id)
    from app.services.rotation_manager import delete_rotation
    delete_rotation(server_id)
    process_manager.forget_server(server_id)

    name = srv.name
    db.session.delete(srv)
    db.session.commit()
    sync_compose_override()
    if is_htmx():
        from app.utils import htmx_oob_toast
        return htmx_oob_toast("success", _("Serveur '%(name)s' supprimé.", name=name))
    flash(_("Serveur '%(name)s' supprimé.", name=name), "success")
    return redirect(url_for("admin.servers_list"))


# ── Véhicules ─────────────────────────────────────────────────────────────────

@admin_bp.route("/vehicles")
@_admin_required
def vehicles():
    cat_filter = request.args.get("cat", "")
    search     = request.args.get("q", "").strip().lower()

    from app.services.mod_scanner import list_mods
    _mod_tags = {c.slug: c for c in CarMeta.query.filter_by(is_mod=True).all()}
    mod_cars = []
    for m in list_mods():
        if not m.get("ok"):
            continue
        tags = _mod_tags.get(m["filename"])
        mod_cars.append({
            "slug": m["filename"],
            "display_name": m["displayName"],
            "category": (tags.category if tags and tags.category else "Mods"),
            "property_2_label": tags.property_2_label if tags else "",
            "property_3_label": tags.property_3_label if tags else "",
            "pi_min": tags.pi_min if tags else None,
            "is_mod": True,
            "cover_url": url_for("admin.mods_cover_view", filename=m["filename"]) if m.get("coverImage") else None,
        })
    mods_count = len(mod_cars)

    if cat_filter == "mods":
        cars = mod_cars
    else:
        q = CarMeta.query.filter_by(is_mod=False).order_by(CarMeta.display_name)
        if cat_filter in _PROP_MAPS["property_1"].values():
            q = q.filter_by(category=cat_filter)
            matching_mods = [m for m in mod_cars if m["category"] == cat_filter]
        elif cat_filter in _PROP_MAPS["property_2"].values():
            q = q.filter_by(property_2_label=cat_filter)
            matching_mods = [m for m in mod_cars if m["property_2_label"] == cat_filter]
        elif cat_filter in _PROP_MAPS["property_3"].values():
            q = q.filter_by(property_3_label=cat_filter)
            matching_mods = [m for m in mod_cars if m["property_3_label"] == cat_filter]
        else:
            matching_mods = mod_cars  # "Tous" : tous les mods, tagués ou non
        cars = q.all()
        if matching_mods:
            cars = sorted(cars + matching_mods, key=lambda c: (c["display_name"] if isinstance(c, dict) else c.display_name).lower())

    if search:
        cars = [c for c in cars
                if search in (c["display_name"] if isinstance(c, dict) else c.display_name).lower()
                or search in (c["slug"] if isinstance(c, dict) else c.slug).lower()]

    from sqlalchemy import func as _func
    _cat_counts = dict(db.session.query(CarMeta.category, _func.count()).group_by(CarMeta.category).all())
    _p2_counts  = dict(db.session.query(CarMeta.property_2_label, _func.count()).group_by(CarMeta.property_2_label).all())
    _p3_counts  = dict(db.session.query(CarMeta.property_3_label, _func.count()).group_by(CarMeta.property_3_label).all())
    _raw_counts = {**_cat_counts, **_p2_counts, **_p3_counts}
    counts = {cat: _raw_counts.get(cat, 0) for cat in _CATEGORY_ORDER}
    total_count = CarMeta.query.filter_by(is_mod=False).count() + mods_count
    if is_htmx():
        return render_template("_partials/vehicle_grid.html", cars=cars)
    return render_template("vehicles.html", cars=cars, cat_filter=cat_filter,
                           search=search, counts=counts, categories=_CATEGORY_ORDER,
                           mods_count=mods_count, total_count=total_count, prop_maps=_PROP_MAPS)


@admin_bp.route("/vehicles/<slug>/upload-image", methods=["POST"])
@_admin_required
def vehicle_upload_image(slug):
    car = CarMeta.query.filter_by(slug=slug).first_or_404()
    f, err = _validate_image_upload()
    if f is None:
        return err
    ext = Path(f.filename).suffix.lower()
    dest = Path(__file__).parent.parent.parent / "media" / "cars" / f"{slug}{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    f.save(str(dest))
    car.image_path = f"cars/{slug}{ext}"
    db.session.commit()
    return jsonify({"ok": True, "image_path": car.image_path})


# ── Tracks ────────────────────────────────────────────────────────────────────

@admin_bp.route("/tracks")
@_admin_required
def tracks():
    all_tracks = TrackMeta.query.order_by(TrackMeta.track_name, TrackMeta.layout).all()
    return render_template("tracks.html", tracks=all_tracks)


@admin_bp.route("/tracks/<int:track_id>/upload-image", methods=["POST"])
@_admin_required
def track_upload_image(track_id):
    track = db.get_or_404(TrackMeta, track_id)
    f, err = _validate_image_upload()
    if f is None:
        return err
    ext = Path(f.filename).suffix.lower()
    # nom avec le tracé : l'image du circuit seul serait remplacée au démarrage (_sync_track_meta)
    safe = re.sub(r"[^a-z0-9]+", "_", f"{track.track_name}_{track.layout}".lower()).strip("_")
    dest = Path(__file__).parent.parent.parent / "media" / "circuits" / f"{safe}{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    f.save(str(dest))
    track.image_path = f"circuits/{safe}{ext}"
    db.session.commit()
    return jsonify({"ok": True, "image_path": track.image_path})


# ── Mods ──────────────────────────────────────────────────────────────────────

@admin_bp.route("/mods")
@login_required
def mods():
    from app.services.mod_scanner import list_mods
    from app.services import mod_assign
    servers = Server.query.filter_by(is_enabled=True).order_by(Server.sort_order, Server.id).all()
    ids = [s.id for s in servers]
    assignments = mod_assign.load_assignments()
    mod_servers = {m["filename"]: mod_assign.servers_of(m["filename"], ids, assignments) for m in list_mods()}
    packs = {}
    for s in servers:
        p = mod_assign.get_pack(s.id)
        if p is not None:
            packs[s.id] = {"filename": p.name, "sizeBytes": p.stat().st_size}
    links = {s.id: mod_assign.get_pack_url(s.id) for s in servers}
    return render_template("mods.html", mods=list_mods(), servers=servers, mod_servers=mod_servers, packs=packs, links=links)


@admin_bp.route("/mods/packs/<int:server_id>/upload", methods=["POST"])
@_admin_required
def mods_pack_upload(server_id):
    """Pack client d'un serveur (archive de l'auteur, ex. installeur d'un circuit), proposé
    au public sur /downloads."""
    from app.services import mod_assign
    if server_id not in mod_assign.enabled_server_ids():
        return jsonify({"ok": False, "error": _("Serveur invalide")}), 404
    if request.content_length and request.content_length > 3 * 1024 * 1024 * 1024:
        return jsonify({"ok": False, "error": _("Fichier trop volumineux (max 3 Go)")}), 413
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "error": _("Aucun fichier fourni")}), 400
    result = mod_assign.save_pack(server_id, f)
    if not result["ok"]:
        return jsonify({"ok": False, "error": _("Archive attendue : .zip, .7z ou .rar")}), 400
    return jsonify(result)


@admin_bp.route("/mods/packs/<int:server_id>/link", methods=["POST"])
@_admin_required
def mods_pack_link(server_id):
    """Lien externe vers le pack de l'auteur (vide = retiré)."""
    from app.services import mod_assign
    if server_id not in mod_assign.enabled_server_ids():
        return jsonify({"ok": False, "error": _("Serveur invalide")}), 404
    if not mod_assign.set_pack_url(server_id, request.form.get("url", "")):
        return jsonify({"ok": False, "error": _("Lien invalide : adresse https:// attendue")}), 400
    return jsonify({"ok": True})


@admin_bp.route("/mods/packs/<int:server_id>/delete", methods=["POST"])
@_admin_required
def mods_pack_delete(server_id):
    from app.services import mod_assign
    if not mod_assign.delete_pack(server_id):
        return jsonify({"ok": False, "error": _("Mod introuvable")}), 404
    return jsonify({"ok": True})


@admin_bp.route("/mods/<path:filename>/servers", methods=["POST"])
@_admin_required
def mods_set_servers(filename):
    """Serveurs qui chargent ce mod (et l'exigent donc de leurs joueurs)."""
    from app.services.mod_scanner import list_mods
    from app.services import mod_assign
    if not any(m["filename"] == filename for m in list_mods()):
        return jsonify({"ok": False, "error": _("Mod introuvable")}), 404
    valid = set(mod_assign.enabled_server_ids())
    try:
        ids = sorted({int(i) for i in request.form.getlist("servers")} & valid)
    except ValueError:
        return jsonify({"ok": False, "error": _("Serveur invalide")}), 400
    mod_assign.set_servers(filename, ids)
    mod_assign.sync_all()
    return jsonify({"ok": True, "servers": ids})


@admin_bp.route("/mods/upload", methods=["POST"])
@_admin_required
def mods_upload():
    from app.services.mod_scanner import save_uploaded_mod
    if request.content_length and request.content_length > 3 * 1024 * 1024 * 1024:
        return jsonify({"ok": False, "error": _("Fichier trop volumineux (max 3 Go)")}), 413
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "error": _("Aucun fichier fourni")}), 400

    cover_f, cover_ext = None, None
    if request.files.get("cover") and request.files["cover"].filename:
        cover_f, err = _validate_image_upload(field="cover")
        if cover_f is None:
            return err
        cover_ext = Path(cover_f.filename).suffix.lower()

    result = save_uploaded_mod(f, cover_file_storage=cover_f, cover_ext=cover_ext)
    if not result["ok"]:
        return jsonify({"ok": False, "error": result["error"]}), 400
    # Un nouveau mod n'est chargé par aucun serveur tant qu'on ne l'a pas affecté (mod_assign) :
    # chargé partout, il serait exigé des joueurs de tous les serveurs.
    from app.services import mod_assign
    mod_assign.set_servers(result["filename"], [])
    return jsonify(result)


@admin_bp.route("/mods/<path:filename>/delete", methods=["POST"])
@_admin_required
def mods_delete(filename):
    from app.services.mod_scanner import delete_mod
    if not delete_mod(filename):
        return jsonify({"ok": False, "error": _("Mod introuvable")}), 404
    tags = CarMeta.query.filter_by(is_mod=True, slug=filename).first()
    if tags:
        db.session.delete(tags)
        db.session.commit()
    from app.services import mod_assign
    mod_assign.forget(filename)
    mod_assign.sync_all()
    return jsonify({"ok": True})


@admin_bp.route("/vehicles/mods/<path:filename>/tags", methods=["POST"])
@_admin_required
def mod_set_tags(filename):
    from app.services.mod_scanner import list_mods
    if not any(m["filename"] == filename for m in list_mods() if m.get("ok")):
        return jsonify({"ok": False, "error": _("Mod introuvable")}), 404
    category = request.form.get("category", "")
    p2       = request.form.get("property_2_label", "")
    p3       = request.form.get("property_3_label", "")
    pi_raw   = request.form.get("pi", "").strip()
    if category and category not in _PROP_MAPS["property_1"].values():
        return jsonify({"ok": False, "error": _("Tag invalide")}), 400
    if p2 and p2 not in _PROP_MAPS["property_2"].values():
        return jsonify({"ok": False, "error": _("Tag invalide")}), 400
    if p3 and p3 not in _PROP_MAPS["property_3"].values():
        return jsonify({"ok": False, "error": _("Tag invalide")}), 400
    pi = None
    if pi_raw:
        try:
            pi = float(pi_raw)
        except ValueError:
            return jsonify({"ok": False, "error": _("PI invalide")}), 400
    tags = CarMeta.query.filter_by(is_mod=True, slug=filename).first()
    if not tags:
        tags = CarMeta(slug=filename, is_mod=True)
        db.session.add(tags)
    tags.category         = category
    tags.property_2_label = p2
    tags.property_3_label = p3
    tags.pi_min = tags.pi_max = pi
    db.session.commit()
    return jsonify({"ok": True, "category": category, "property_2_label": p2, "property_3_label": p3, "pi": pi})


@admin_bp.route("/mods/<path:filename>/cover", methods=["POST"])
@_admin_required
def mods_cover_upload(filename):
    from app.services.mod_scanner import save_mod_cover
    f, err = _validate_image_upload()
    if f is None:
        return err
    ext = Path(f.filename).suffix.lower()
    result = save_mod_cover(filename, f, ext)
    if not result["ok"]:
        return jsonify({"ok": False, "error": result["error"]}), 404
    return jsonify(result)


@admin_bp.route("/mods/<path:filename>/cover", methods=["GET"])
@login_required
def mods_cover_view(filename):
    from app.services.mod_scanner import get_cover_path
    cover = get_cover_path(filename)
    if cover is None:
        abort(404)
    return send_from_directory(cover.parent, cover.name)
