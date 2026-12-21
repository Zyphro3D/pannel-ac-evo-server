import os
import secrets
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


# Dossier des données du panel (secrets générés, réglages). PANEL_DATA_DIR permet de le
# déplacer, par exemple pour ne pas écrire dans le dépôt pendant les tests.
DATA_DIR = Path(os.environ.get("PANEL_DATA_DIR") or (Path(__file__).parent / "data"))


def _generated_secret(name: str, file_name: str, length: int = 32) -> str:
    """Secret technique : variable d'environnement si elle est posée, sinon un fichier de data/
    généré au 1er démarrage. Aucun .env n'est donc nécessaire pour démarrer le panel, et la clé
    survit aux redémarrages (sinon toutes les sessions tomberaient à chaque relance)."""
    value = os.environ.get(name, "").strip()
    if value:
        return value
    path = DATA_DIR / file_name
    try:
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    except OSError:
        pass
    value = secrets.token_hex(length)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n", encoding="utf-8")
        path.chmod(0o600)
    except OSError:
        # Dossier en lecture seule : le panel démarre quand même, mais les sessions ne survivront
        # pas au redémarrage. Signalé au démarrage par app/__init__.py (journal sécurité).
        pass
    return value


# Défauts des messages du bot TCP — réutilisés tels quels par ace_tcp_client.py
# (paramètre par défaut de _welcome_loop_native/docker et fallback de _tcp_cfg_from_settings)
# pour éviter que les 2 côtés divergent si un seul est modifié.
DEFAULT_BOT_MSG_WELCOME = "Bienvenue {name} !"
DEFAULT_BOT_MSG_DISCORD = "Rejoins le discord : {discord_url}"
DEFAULT_BOT_MSG_SITE    = "Retrouve tes resultats et evenements sur : {site_url}"
DEFAULT_BOT_WELCOME_DELAY = 20   # secondes entre la connexion du joueur et l'accueil


class Config:
    SECRET_KEY          = _generated_secret("SECRET_KEY", "secret.key")
    ADMIN_USERNAME      = os.environ.get("ADMIN_USERNAME", "admin")
    # Vide = aucun mot de passe imposé : le 1er démarrage en génère un (app/__init__.py,
    # _seed_admin_accounts) et l'écrit dans data/premier-acces.txt.
    ADMIN_PASSWORD      = os.environ.get("ADMIN_PASSWORD", "")
    SUPERADMIN_USERNAME = os.environ.get("SUPERADMIN_USERNAME", "superadmin")
    SUPERADMIN_PASSWORD = os.environ.get("SUPERADMIN_PASSWORD", "")
    # Plafond par défaut d'un corps de requête (Waitress accepte jusqu'à 3,2 Go pour les mods) :
    # les routes d'envoi de mods et de sauvegardes le relèvent elles-mêmes (request.max_content_length).
    MAX_CONTENT_LENGTH  = 64 * 1024 * 1024

    # Dossier contenant les fichiers de config JSON du panel
    CONFIGS_DIR = os.environ.get("CONFIGS_DIR", "/aceserver/configs")

    # Dossier d'installation du serveur de jeu.
    ACESERVER_DIR = os.environ.get("ACESERVER_DIR", "/aceserver")

    ACESERVER_EXE_PATH = os.environ.get(
        "ACESERVER_EXE_PATH",
        os.path.join(ACESERVER_DIR, "AssettoCorsaEVOServer.exe"),
    )
    CARS_JSON_PATH = os.environ.get(
        "CARS_JSON_PATH",
        os.path.join(ACESERVER_DIR, "cars.json"),
    )
    EVENTS_PRACTICE_JSON_PATH = os.environ.get(
        "EVENTS_PRACTICE_JSON_PATH",
        os.path.join(ACESERVER_DIR, "events_practice.json"),
    )
    EVENTS_RACE_JSON_PATH = os.environ.get(
        "EVENTS_RACE_JSON_PATH",
        os.path.join(ACESERVER_DIR, "events_race_weekend.json"),
    )
    # Freeroam (serveur 0.10+) : carte Eifel et ses points d'apparition
    EVENTS_FREEROAM_JSON_PATH = os.environ.get(
        "EVENTS_FREEROAM_JSON_PATH",
        os.path.join(ACESERVER_DIR, "events_freeroam.json"),
    )

    # Bibliothèque de mods partagée entre le panel et tous les serveurs de jeu
    # (montée dans chaque container ace-server-* sur le dossier Wine
    # "Saved Games/ACE-Server/mods" que ServerLauncher.exe scanne nativement).
    MODS_DIR = os.environ.get("MODS_DIR", os.path.join(ACESERVER_DIR, "mods"))

    ACESERVER_HTTP_PORT = int(os.environ.get("ACESERVER_HTTP_PORT") or 8081)
    ACESERVER_TCP_HOST  = os.environ.get("ACESERVER_TCP_HOST", "127.0.0.1")
    ACESERVER_TCP_PORT  = int(os.environ.get("ACESERVER_TCP_PORT")  or 9700)

    # ── Client TCP (chat in-game + leaderboard temps réel) ────────────────────
    # Steam ID du "bot" qui se connecte au serveur (laisser vide pour désactiver)
    ACE_BOT_STEAM_ID       = os.environ.get("ACE_BOT_STEAM_ID",       "")
    ACE_BOT_CAR_MODEL      = os.environ.get("ACE_BOT_CAR_MODEL",      "preset_190e_mech_1")
    ACE_BOT_IS_ADMIN       = os.environ.get("ACE_BOT_IS_ADMIN",       "false")
    ACE_BOT_MSG_WELCOME    = os.environ.get("ACE_BOT_MSG_WELCOME",    DEFAULT_BOT_MSG_WELCOME)
    ACE_BOT_MSG_DISCORD    = os.environ.get("ACE_BOT_MSG_DISCORD",    DEFAULT_BOT_MSG_DISCORD)
    ACE_BOT_MSG_SITE       = os.environ.get("ACE_BOT_MSG_SITE",       DEFAULT_BOT_MSG_SITE)
    ACE_BOT_NAME           = os.environ.get("ACE_BOT_NAME", "")
    ACE_BOT_WELCOME_DELAY  = os.environ.get("ACE_BOT_WELCOME_DELAY", str(DEFAULT_BOT_WELCOME_DELAY))
    DISCORD_WEBHOOK_URL        = os.environ.get("DISCORD_WEBHOOK_URL", "")
    DISCORD_PILOTS_WEBHOOK_URL = os.environ.get("DISCORD_PILOTS_WEBHOOK_URL", "")
    DISCORD_RACE_WEBHOOK_URL   = os.environ.get("DISCORD_RACE_WEBHOOK_URL", "")
    DISCORD_NOTIFY_SESSION_SUMMARY = os.environ.get("DISCORD_NOTIFY_SESSION_SUMMARY", "false").lower() == "true"
    ACCESS_CONTROL_ENABLED = os.environ.get("ACCESS_CONTROL_ENABLED", "false").lower() == "true"
    ACCESS_APPROVED_ONLY   = os.environ.get("ACCESS_APPROVED_ONLY", "false").lower() == "true"
    DISCORD_INVITE_URL         = os.environ.get("DISCORD_INVITE_URL", "")
    RESULTS_INGEST_SECRET      = os.environ.get("RESULTS_INGEST_SECRET", "")
    REQUIRE_EMAIL_CONFIRMATION = os.environ.get("REQUIRE_EMAIL_CONFIRMATION", "false").lower() == "true"
    SERVER_SHOW_CONSOLE = os.environ.get("SERVER_SHOW_CONSOLE", "true").lower() == "true"

    # ── Base de données ───────────────────────────────────────────────────────
    SQLALCHEMY_DATABASE_URI     = os.environ.get("DATABASE_URL", "sqlite:///ace_evo.db")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS   = {"connect_args": {"check_same_thread": False}}

    # ── Email ─────────────────────────────────────────────────────────────────
    MAIL_SERVER   = os.environ.get("MAIL_SERVER",   "")
    MAIL_PORT     = int(os.environ.get("MAIL_PORT") or 587)
    MAIL_USE_TLS  = os.environ.get("MAIL_USE_TLS",  "true").lower() == "true"
    MAIL_TLS_VERIFY = os.environ.get("MAIL_TLS_VERIFY", "true").lower() == "true"
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_FROM     = os.environ.get("MAIL_FROM",     "")
    MAIL_ADMIN    = os.environ.get("MAIL_ADMIN",    "")

    # URL publique du panel (pour les liens dans les emails)
    PANEL_URL = os.environ.get("PANEL_URL", "http://localhost:4300")

    # ── i18n ─────────────────────────────────────────────────────────────────
    BABEL_DEFAULT_LOCALE    = os.environ.get("DEFAULT_LOCALE", "fr")
    BABEL_SUPPORTED_LOCALES = ["fr", "en", "es", "de", "it"]

    # ── Fuseau horaire ────────────────────────────────────────────────────────
    PANEL_TIMEZONE = os.environ.get("PANEL_TIMEZONE", "Europe/Paris")

    # ── Historique des tours en direct ──────────────────────────────────────
    LAP_HISTORY_RETENTION_MONTHS = os.environ.get("LAP_HISTORY_RETENTION_MONTHS", "6")

    # ── Personnalisation du panel ─────────────────────────────────────────────
    PANEL_TITLE      = os.environ.get("PANEL_TITLE",      "AC EVO Panel")
    PANEL_BANNER_IMG = os.environ.get("PANEL_BANNER_IMG", "")   # nom de fichier dans media/banner/
    PANEL_LOGO_IMG   = os.environ.get("PANEL_LOGO_IMG",   "")   # nom de fichier dans media/banner/
    PANEL_GITHUB_URL = os.environ.get("PANEL_GITHUB_URL", "https://github.com/Zyphro3D/pannel-ac-evo-server")

    # ── SteamCMD (mise à jour du serveur de jeu) ─────────────────────────────
    # Le mot de passe Steam n'est jamais persisté : saisi à chaque mise à jour via le
    # formulaire (voir container_mgmt.py), donc pas de STEAM_PASSWORD ici.
    STEAMCMD_PATH     = os.environ.get("STEAMCMD_PATH",     "/opt/steamcmd/steamcmd.sh")
    STEAM_USERNAME    = os.environ.get("STEAM_USERNAME",    "anonymous")

    # ── Mode de déploiement ───────────────────────────────────────────────────
    # "docker_split" = panel contrôle le container aceserver (recommandé en prod)
    # "docker"       = Wine dans le même container
    # "native"       = Windows subprocess (legacy)
    # Lu directement dans l'environnement par les services (DEPLOY_MODE) ; l'image Docker le fixe.

    # ── Cookies / Session ─────────────────────────────────────────────────────
    SESSION_COOKIE_HTTPONLY  = True
    SESSION_COOKIE_SAMESITE  = "Lax"
    SESSION_COOKIE_SECURE    = os.environ.get("SESSION_COOKIE_SECURE", "true").lower() == "true"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=2)
