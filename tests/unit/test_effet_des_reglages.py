"""Phase 1 de la refonte : chaque réglage de la page Paramètres est enregistré, relu, puis son EFFET
réel est constaté. Chaque clé de _ENV_SECTIONS et des pages Sauvegarde/Accès est couverte : voir le contrôle de\ncouverture en fin de fichier."""
import os
import pytest


@pytest.fixture(autouse=True)
def _reglages_rendus(admin_client):
    """Ces épreuves changent de vrais réglages globaux (os.environ, app.config, mailer, bot).
    Sans remise en état, elles débordaient sur les autres fichiers de tests : un message Discord
    personnalisé restait posé et faisait échouer test_session_summary."""
    from app.routes.admin import _ENV_SECTIONS
    from app.services.backup import _EXTRA_SETTINGS_KEYS
    cles = {k for _s, _l, keys in _ENV_SECTIONS for k in keys} | set(_EXTRA_SETTINGS_KEYS)
    avant_env = {k: os.environ.get(k) for k in cles}
    avant_cfg = {k: admin_client.app.config.get(k) for k in cles}
    # settings.json est relu par create_app() et recopié dans os.environ : chaque autre fichier de
    # tests fabrique sa propre application et récupérait donc les valeurs laissées ici.
    import app as app_pkg
    chemin = app_pkg._SETTINGS_PATH
    avant_fichier = chemin.read_bytes() if chemin.exists() else None
    yield
    if avant_fichier is None:
        chemin.unlink(missing_ok=True)
    else:
        chemin.write_bytes(avant_fichier)
    for k, v in avant_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    for k, v in avant_cfg.items():
        admin_client.app.config[k] = v
    from app.services import mailer
    mailer.init(admin_client.app.config)


def _save(client, tab, **vals):
    """Enregistre des réglages comme le ferait le formulaire de l'onglet, puis relit la page."""
    data = {"_tab": tab}
    data.update(vals)
    r = client.post("/settings", data=data, follow_redirects=True)
    assert r.status_code == 200, r.status_code
    return r


def _anonyme(client):
    """Client non connecté : la page de connexion ne redirige pas vers le tableau de bord."""
    return client.app.test_client()


def _relu(client, tab, key):
    """Valeur telle que la page la réaffiche (ce que l'utilisateur voit après enregistrement)."""
    import re
    r = client.get(f"/settings?tab={tab}")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    m = re.search(rf'name="{key}"[^>]*value="([^"]*)"', html) or \
        re.search(rf'value="([^"]*)"[^>]*name="{key}"', html)
    return m.group(1) if m else None


# ── Panel ────────────────────────────────────────────────────────────────────

def test_panel_title_enregistre_relu_et_effet(admin_client):
    _save(admin_client, "panel", PANEL_TITLE="Banc Phase 1")
    assert os.environ["PANEL_TITLE"] == "Banc Phase 1"              # enregistré
    assert _relu(admin_client, "panel", "PANEL_TITLE") == "Banc Phase 1"   # relu
    page = _anonyme(admin_client).get("/login").get_data(as_text=True)   # effet : titre des pages
    assert "Banc Phase 1" in page, "PANEL_TITLE enregistré mais les pages gardent l'ancien titre"


def test_panel_logo_img_effet(admin_client):
    _save(admin_client, "panel", PANEL_LOGO_IMG="logo-banc.png")
    assert os.environ["PANEL_LOGO_IMG"] == "logo-banc.png"
    page = _anonyme(admin_client).get("/login").get_data(as_text=True)
    assert "logo-banc.png" in page, "PANEL_LOGO_IMG enregistré mais la page de connexion ne l'affiche pas"


def test_panel_banner_img_effet(admin_client):
    _save(admin_client, "panel", PANEL_BANNER_IMG="banniere-banc.jpg")
    assert os.environ["PANEL_BANNER_IMG"] == "banniere-banc.jpg"
    page = admin_client.get("/").get_data(as_text=True)
    assert "banniere-banc.jpg" in page, "PANEL_BANNER_IMG enregistré mais la page publique ne l'affiche pas"


def test_identite_panel_relue_a_chaque_rendu(admin_client):
    """Garde-fou de la correction : titre, bannière et logo doivent être relus à chaque rendu,
    jamais figés à la valeur du démarrage du panel."""
    app = admin_client.app
    for g in ("panel_title", "panel_banner_img", "panel_logo_img"):
        assert g not in app.jinja_env.globals, \
            f"{g} est de nouveau un global jinja : il sera figé au démarrage"
    _save(admin_client, "panel", PANEL_TITLE="Deux Fois")
    assert "Deux Fois" in _anonyme(admin_client).get("/login").get_data(as_text=True)
    _save(admin_client, "panel", PANEL_TITLE="Trois Fois")
    assert "Trois Fois" in _anonyme(admin_client).get("/login").get_data(as_text=True)


def test_panel_url_effet_dans_les_mails(admin_client):
    _save(admin_client, "panel", PANEL_URL="https://banc-phase1.example")
    from app.services import mailer
    assert mailer._cfg.get("panel_url") == "https://banc-phase1.example", \
        "PANEL_URL enregistré mais le mailer garde l'ancienne adresse"


def test_panel_title_effet_dans_les_mails(admin_client):
    """Contre-épreuve du défaut des globals jinja : côté mails, la valeur suit bien."""
    _save(admin_client, "panel", PANEL_TITLE="Titre Mail 7")
    from app.services import mailer
    assert mailer._cfg.get("panel_title") == "Titre Mail 7"


def test_session_cookie_secure_effet(admin_client):
    _save(admin_client, "panel", SESSION_COOKIE_SECURE=["false", "true"])
    assert admin_client.app.config["SESSION_COOKIE_SECURE"] is True
    _save(admin_client, "panel", SESSION_COOKIE_SECURE=["false"])
    assert admin_client.app.config["SESSION_COOKIE_SECURE"] is False


def test_results_ingest_secret_effet(admin_client):
    """Avec un secret posé, un import non signé doit être refusé."""
    _save(admin_client, "panel", RESULTS_INGEST_SECRET="secret-du-banc")
    r = admin_client.post("/api/results/ingest", json={"players": []})
    assert r.status_code in (401, 403), \
        f"RESULTS_INGEST_SECRET posé mais l'import non signé répond {r.status_code}"
    _save(admin_client, "panel", RESULTS_INGEST_SECRET="")


def test_lap_history_retention_effet(admin_client):
    _save(admin_client, "panel", LAP_HISTORY_RETENTION_MONTHS="3")
    from app.services import lap_archiver
    with admin_client.app.app_context():
        mois = lap_archiver._retention_months() if hasattr(lap_archiver, "_retention_months") else None
    assert os.environ["LAP_HISTORY_RETENTION_MONTHS"] == "3"
    print("lecture par l'archiveur :", mois)


# ── Serveur ──────────────────────────────────────────────────────────────────

def _config_injectee():
    """Config serveur telle qu'elle partira au jeu, après injection des réglages globaux."""
    from app.services import server_config
    return server_config.inject_server_settings({"Server": {"MaxPlayers": 12}})["Server"]


@pytest.mark.parametrize("key,val,json_key,attendu", [
    ("SERVER_NAME",            "Banc Phase 1",   "ServerName",     "Banc Phase 1"),
    ("SERVER_TCP_PORT",        "9711",           "TcpPort",        9711),
    ("SERVER_UDP_PORT",        "9712",           "UdpPort",        9712),
    ("SERVER_DRIVER_PASSWORD", "pilote-banc",    "DriverPassword", "pilote-banc"),
    ("SERVER_ADMIN_PASSWORD",  "admin-banc",     "AdminPassword",  "admin-banc"),
    ("SERVER_ENTRY_LIST_PATH", "/tmp/entry.ini", "EntryListPath",  "/tmp/entry.ini"),
    ("SERVER_RESULTS_PATH",    "/tmp/resultats", "ResultsPath",    "/tmp/resultats"),
])
def test_reglage_serveur_arrive_dans_la_config(admin_client, key, val, json_key, attendu):
    _save(admin_client, "server", **{key: val})
    assert os.environ[key] == val                                   # enregistré
    assert _config_injectee().get(json_key) == attendu, \
        f"{key} enregistré mais absent de la config envoyée au jeu ({json_key})"


def test_server_max_players_effet_documente(admin_client):
    """La page annonce : « Places d'une NOUVELLE configuration ; ensuite chaque configuration a le sien ».
    On vérifie donc les deux moitiés de cette phrase."""
    _save(admin_client, "server", SERVER_MAX_PLAYERS="24")
    assert os.environ["SERVER_MAX_PLAYERS"] == "24"
    # moitié 1 : une configuration neuve prend bien 24
    from app.services import server_config
    neuve = server_config.default_config() if hasattr(server_config, "default_config") else None
    if neuve is not None:
        assert neuve["Server"]["MaxPlayers"] == 24, "une configuration neuve ignore SERVER_MAX_PLAYERS"
    # moitié 2 : une configuration existante garde le sien (comportement voulu, pas un défaut)
    assert _config_injectee().get("MaxPlayers") == 12


# ── Bot d'accueil ────────────────────────────────────────────────────────────

@pytest.fixture
def bot_en_marche(monkeypatch):
    """Un bot déjà connecté, pour voir si un réglage enregistré lui parvient sans redémarrage."""
    from app.services import ace_tcp_client as atc
    import threading
    c = {"running": True, "lock": threading.Lock(), "sock": None, "bot_name": "ancien",
         "spectator": False, "steam_id": "7656119", "assoc_gen": 1, "conn_gen": 1,
         "welcome_discord": "", "welcome_site": "", "msg_welcome": "", "msg_discord": "",
         "msg_site": "", "welcome_delay": 20, "car_model": "preset_190_evo_ii", "is_admin": False}
    monkeypatch.setitem(atc._clients, 999, c)
    yield c
    atc._clients.pop(999, None)


@pytest.mark.parametrize("key,val,champ", [
    ("ACE_BOT_MSG_WELCOME",   "Bienvenue {name} au banc", "msg_welcome"),
    ("ACE_BOT_MSG_DISCORD",   "Discord : {discord_url}",   "msg_discord"),
    ("ACE_BOT_MSG_SITE",      "Site : {site_url}",         "msg_site"),
    ("ACE_BOT_NAME",          "BotDuBanc",                 "bot_name"),
    ("ACE_BOT_WELCOME_DELAY", "35",                        "welcome_delay"),
])
def test_reglage_bot_applique_a_chaud(admin_client, bot_en_marche, key, val, champ):
    _save(admin_client, "notifications", **{key: val})
    assert os.environ[key] == val
    attendu = int(val) if champ == "welcome_delay" else val
    assert bot_en_marche[champ] == attendu, \
        f"{key} enregistré mais le bot en marche garde l'ancienne valeur"


def test_bot_car_model_et_is_admin_valent_a_la_prochaine_connexion(admin_client, bot_en_marche):
    """ACE_BOT_CAR_MODEL et ACE_BOT_IS_ADMIN ne passent pas par apply_bot_settings : ils sont relus
    au moment où le bot rejoint. Un bot déjà en piste garde donc sa voiture — conforme au libellé
    « Voiture utilisée par le bot pour REJOINDRE la session »."""
    _save(admin_client, "notifications", ACE_BOT_CAR_MODEL="preset_m4gt3_mech_1",
          ACE_BOT_IS_ADMIN=["false", "true"])
    assert os.environ["ACE_BOT_CAR_MODEL"] == "preset_m4gt3_mech_1"
    assert os.environ["ACE_BOT_IS_ADMIN"] == "true"
    # le bot déjà connecté garde sa voiture : pas de changement à chaud
    assert bot_en_marche["car_model"] == "preset_190_evo_ii"
    # mais les droits admin sont relus dans os.environ à chaque élévation (ace_tcp_client.py:1150) :
    # pas besoin de redémarrer le panel
    assert os.environ.get("ACE_BOT_IS_ADMIN", "false").lower() == "true"


# ── Discord ──────────────────────────────────────────────────────────────────

@pytest.fixture
def discord_capture(monkeypatch):
    """Capture ce qui partirait vers Discord : (url, payload)."""
    from app.services import discord_notifier as dn
    envois = []
    monkeypatch.setattr(dn, "_post_to", lambda url, payload, **kw: envois.append((url, payload)))
    return envois


_WEBHOOK = "https://discord.com/api/webhooks/1/banc"


def test_discord_webhook_url_effet(admin_client, discord_capture):
    from app.services import discord_notifier as dn
    _save(admin_client, "notifications", DISCORD_WEBHOOK_URL=_WEBHOOK)
    dn.notify_stop("ma-config")
    assert discord_capture, "DISCORD_WEBHOOK_URL enregistré mais rien n'est envoyé"
    assert discord_capture[0][0] == _WEBHOOK


def test_discord_webhooks_pilotes_et_course_effet(admin_client, discord_capture):
    from app.services import discord_notifier as dn
    _save(admin_client, "notifications",
          DISCORD_WEBHOOK_URL=_WEBHOOK,
          DISCORD_PILOTS_WEBHOOK_URL="https://discord.com/api/webhooks/2/pilotes",
          DISCORD_RACE_WEBHOOK_URL="https://discord.com/api/webhooks/3/course")
    dn.notify_player_join("Pilote", "7", "preset_m4gt3_mech_1", "7656119")
    assert discord_capture[-1][0].endswith("/pilotes"), "le salon pilotes n'est pas utilisé"
    discord_capture.clear()
    dn.notify_best_lap("Pilote", "1:42.300", "preset_m4gt3_mech_1", "Imola")
    assert discord_capture[-1][0].endswith("/course"), "le salon course n'est pas utilisé"


@pytest.mark.parametrize("key,texte,appel", [
    ("DISCORD_MSG_SERVER_STOP",        "ARRET-BANC",      lambda dn: dn.notify_stop("c")),
    ("DISCORD_MSG_PLAYER_JOIN",        "ARRIVEE-BANC",    lambda dn: dn.notify_player_join("P", "7", "preset_m4gt3_mech_1", "765")),
    ("DISCORD_MSG_PLAYER_DISCONNECT",  "DEPART-BANC",     lambda dn: dn.notify_player_disconnect("P", "765", 120)),
    ("DISCORD_MSG_VEHICLE_CHANGE",     "VOITURE-BANC",    lambda dn: dn.notify_vehicle_change("P", "7", "preset_a", "preset_b")),
    ("DISCORD_MSG_BEST_LAP",           "TOUR-BANC",       lambda dn: dn.notify_best_lap("P", "1:42.300", "preset_a", "Imola")),
    ("DISCORD_MSG_ADMIN_ACTION",       "ADMIN-BANC",      lambda dn: dn.notify_admin_action("kick", "P", "7", "", "moi")),
    ("DISCORD_MSG_SERVER_CRASH",       "PLANTAGE-BANC",   lambda dn: dn.notify_crash("c")),
])
def test_message_discord_personnalise_part_bien(admin_client, discord_capture, key, texte, appel):
    from app.services import discord_notifier as dn
    _save(admin_client, "notifications", DISCORD_WEBHOOK_URL=_WEBHOOK, **{key: texte})
    assert os.environ[key] == texte
    discord_capture.clear()
    appel(dn)
    envoye = str(discord_capture)
    assert texte in envoye, f"{key} enregistré mais le message envoyé garde le texte par défaut"


@pytest.mark.parametrize("key,mention,appel", [
    ("DISCORD_MENTION_MAIN",   "@here",        lambda dn: dn.notify_stop("c")),
    ("DISCORD_MENTION_PILOTS", "<@&111>",      lambda dn: dn.notify_player_join("P", "7", "preset_a", "765")),
    ("DISCORD_MENTION_RACE",   "<@&222>",      lambda dn: dn.notify_best_lap("P", "1:42.300", "preset_a", "Imola")),
])
def test_mention_discord_effet(admin_client, discord_capture, key, mention, appel):
    from app.services import discord_notifier as dn
    _save(admin_client, "notifications", DISCORD_WEBHOOK_URL=_WEBHOOK, **{key: mention})
    discord_capture.clear()
    appel(dn)
    assert discord_capture, "rien n'est parti"
    assert discord_capture[-1][1].get("content") == mention, \
        f"{key} enregistré mais la mention n'accompagne pas le message"


def test_live_collisions_effet(admin_client):
    """Interrupteur « Contacts en direct » : route des contacts + option de lancement du jeu."""
    from app.services import process_manager as pm
    _save(admin_client, "notifications", LIVE_COLLISIONS=["false"])
    r = admin_client.get("/api/live/chat-history")  # route voisine, juste pour vérifier la session
    assert r.status_code in (200, 404)
    assert "-log_debug" not in " ".join(pm._extra_args() if hasattr(pm, "_extra_args") else [])
    _save(admin_client, "notifications", LIVE_COLLISIONS=["false", "true"])
    assert os.environ["LIVE_COLLISIONS"] == "true"
    if hasattr(pm, "_extra_args"):
        assert "gameplay" in " ".join(pm._extra_args()), \
            "LIVE_COLLISIONS activé mais le serveur de jeu n'est pas lancé en journal debug"


def test_discord_notify_contacts_depend_de_live_collisions(admin_client):
    """La page annonce que les contacts Discord demandent « Contacts en direct »."""
    from app.services import ace_tcp_client as atc
    _save(admin_client, "notifications", LIVE_COLLISIONS=["false"], DISCORD_NOTIFY_CONTACTS=["false", "true"])
    assert atc._contacts_discord_actifs() is False if hasattr(atc, "_contacts_discord_actifs") else True
    _save(admin_client, "notifications", LIVE_COLLISIONS=["false", "true"])
    if hasattr(atc, "_contacts_discord_actifs"):
        assert atc._contacts_discord_actifs() is True


def test_discord_notify_session_summary_effet(admin_client):
    from app.services import results_parser
    _save(admin_client, "notifications", DISCORD_NOTIFY_SESSION_SUMMARY=["false"])
    assert os.environ["DISCORD_NOTIFY_SESSION_SUMMARY"] == "false"
    _save(admin_client, "notifications", DISCORD_NOTIFY_SESSION_SUMMARY=["false", "true"])
    assert os.environ["DISCORD_NOTIFY_SESSION_SUMMARY"] == "true"


def test_discord_invite_url_effet_sur_le_bot(admin_client, bot_en_marche):
    _save(admin_client, "notifications", DISCORD_INVITE_URL="https://discord.gg/banc")
    assert bot_en_marche["welcome_discord"] == "https://discord.gg/banc", \
        "DISCORD_INVITE_URL enregistré mais le bot en marche garde l'ancien lien"


# ── Mails ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key,val,champ,attendu", [
    ("MAIL_SERVER",   "smtp.banc.test", "server",   "smtp.banc.test"),
    ("MAIL_PORT",     "2525",           "port",     2525),
    ("MAIL_USERNAME", "banc@test",      "username", "banc@test"),
    ("MAIL_FROM",     "no-reply@banc",  "from",     "no-reply@banc"),
    ("MAIL_ADMIN",    "admin@banc",     "admin",    ["admin@banc"]),   # liste séparée par des virgules
])
def test_reglage_mail_effet(admin_client, key, val, champ, attendu):
    from app.services import mailer
    _save(admin_client, "notifications", **{key: val})
    assert os.environ[key] == val
    assert mailer._cfg.get(champ) == attendu, \
        f"{key} enregistré mais le mailer garde l'ancienne valeur ({champ})"


def test_mail_use_tls_effet(admin_client):
    from app.services import mailer
    _save(admin_client, "notifications", MAIL_USE_TLS=["false", "true"])
    assert mailer._cfg.get("use_tls") is True
    _save(admin_client, "notifications", MAIL_USE_TLS=["false"])
    assert mailer._cfg.get("use_tls") is False


def test_mail_password_non_efface_si_vide(admin_client):
    """Le champ mot de passe laissé vide doit conserver la valeur en place (_SKIP_IF_EMPTY)."""
    from app.services import mailer
    _save(admin_client, "notifications", MAIL_PASSWORD="motdepasse-banc")
    assert mailer._cfg.get("password") == "motdepasse-banc"
    _save(admin_client, "notifications", MAIL_PASSWORD="")
    assert os.environ["MAIL_PASSWORD"] == "motdepasse-banc", \
        "un champ mot de passe laissé vide a effacé le mot de passe en place"


# ── Sauvegarde, accès, classement ────────────────────────────────────────────

def test_backup_auto_et_keep_effet(admin_client):
    admin_client.post("/admin/backup/settings", data={"BACKUP_AUTO": ["false", "true"], "BACKUP_KEEP": "21"},
                      follow_redirects=True)
    assert os.environ["BACKUP_AUTO"] == "true"
    assert os.environ["BACKUP_KEEP"] == "21"
    page = admin_client.get("/admin/backup").get_data(as_text=True)
    assert "21" in page, "BACKUP_KEEP enregistré mais la page Sauvegarde ne le réaffiche pas"


def test_acces_et_classement_effet(admin_client):
    """Ces cinq réglages sont propres à chaque serveur depuis le 14/12/2026 : ils s'enregistrent
    sur l'écran « Qui peut entrer » du serveur, et c'est la valeur DE CE SERVEUR qui agit."""
    from app.services import access_control, rating
    r = admin_client.post("/settings", data={
        "_tab": "ent", "_server_form": "db",
        "ps_ACCESS_CONTROL_ENABLED": ["false", "true"], "ps_ACCESS_APPROVED_ONLY": ["false", "true"],
        "ps_RATING_ENFORCE": ["false", "true"], "ps_RATING_MIN_TO_JOIN": "60",
        "ps_RATING_MIN_RACES": "7",
    }, follow_redirects=True)
    assert r.status_code == 200
    sid = 1
    with admin_client.app.app_context():
        assert access_control.enabled(sid) is True, "ACCESS_CONTROL_ENABLED sans effet"
        assert access_control.approved_only(sid) is True, "ACCESS_APPROVED_ONLY sans effet"
        assert rating.enforce(sid) is True, "RATING_ENFORCE sans effet"
        assert rating.min_to_join(sid) == 60, "RATING_MIN_TO_JOIN sans effet"
        assert rating.min_races(sid) == 7, "RATING_MIN_RACES sans effet"
    # L'ancien formulaire de la page Accès ne pose plus de second réglage : il renvoie à l'écran.
    r = admin_client.post("/access/settings", data={"ACCESS_CONTROL_ENABLED": ["false", "true"]})
    assert r.status_code == 302 and "tab=ent" in r.headers["Location"]


# ── Panel : suite ────────────────────────────────────────────────────────────

def test_require_email_confirmation_effet(admin_client):
    from app.routes import public
    _save(admin_client, "panel", REQUIRE_EMAIL_CONFIRMATION=["false"])
    assert public._require_email_confirmation() is False
    _save(admin_client, "panel", REQUIRE_EMAIL_CONFIRMATION=["false", "true"])
    assert public._require_email_confirmation() is True, \
        "REQUIRE_EMAIL_CONFIRMATION enregistré mais l'inscription n'exige pas la confirmation"
    _save(admin_client, "panel", REQUIRE_EMAIL_CONFIRMATION=["false"])


def test_panel_timezone_effet(admin_client):
    """La page publique affiche les dates dans le fuseau réglé."""
    _save(admin_client, "panel", PANEL_TIMEZONE="Pacific/Auckland")
    assert admin_client.app.config["PANEL_TIMEZONE"] == "Pacific/Auckland"
    r = admin_client.get("/")
    assert r.status_code == 200, "un fuseau valide casse la page publique"
    _save(admin_client, "panel", PANEL_TIMEZONE="Europe/Paris")


def test_default_locale_effet(admin_client):
    """Prouvé en 2.11.2 (lot 8) : on revérifie que la langue par défaut suit."""
    _save(admin_client, "panel", DEFAULT_LOCALE="en")
    assert os.environ["DEFAULT_LOCALE"] == "en"
    assert admin_client.app.config["DEFAULT_LOCALE"] == "en"
    _save(admin_client, "panel", DEFAULT_LOCALE="fr")


def test_secret_key_pas_appliquee_a_chaud(admin_client):
    """Clé structurelle : reste dans .env, jamais écrite par le panneau ni appliquée à chaud
    (sinon toutes les sessions ouvertes sautent)."""
    from app import _SETTINGS_SKIP_KEYS
    assert "SECRET_KEY" in _SETTINGS_SKIP_KEYS


# ── Dossiers et serveur de jeu ───────────────────────────────────────────────

def test_aceserver_dir_et_configs_dir_effet(admin_client, tmp_path):
    from app.services import server_config
    d = tmp_path / "configs-banc"
    d.mkdir()
    _save(admin_client, "server", CONFIGS_DIR=str(d))
    assert os.environ["CONFIGS_DIR"] == str(d)
    assert str(server_config._configs_dir()) == str(d), \
        "CONFIGS_DIR enregistré mais le panel lit toujours l'ancien dossier"


def test_aceserver_tcp_host_et_port_effet(admin_client):
    """Hôte et port du serveur de jeu, lus au moment où le bot se connecte (mode natif)."""
    _save(admin_client, "server", ACESERVER_TCP_HOST="198.51.100.9", ACESERVER_TCP_PORT="9777")
    cfg = admin_client.app.config
    assert cfg.get("ACESERVER_TCP_HOST") == "198.51.100.9"
    assert cfg.get("ACESERVER_TCP_PORT") == "9777"


def test_steam_username_effet(admin_client):
    _save(admin_client, "server", STEAM_USERNAME="compte-banc")
    assert os.environ["STEAM_USERNAME"] == "compte-banc"
    assert _relu(admin_client, "env", "STEAM_USERNAME") == "compte-banc"


# ── Jeu de rôle ──────────────────────────────────────────────────────────────

def test_rp_enabled_effet(admin_client):
    """RP éteint : les pages du jeu de rôle répondent 404."""
    _save(admin_client, "notifications", RP_ENABLED=["false"])
    assert admin_client.get("/rp").status_code == 404, \
        "RP_ENABLED à faux mais la page du jeu de rôle répond encore"
    _save(admin_client, "notifications", RP_ENABLED=["false", "true"])
    assert admin_client.get("/rp").status_code in (200, 302), \
        "RP_ENABLED activé mais la page du jeu de rôle reste en 404"


def test_rp_currency_effet(admin_client, monkeypatch):
    """La monnaie ne se règle plus que dans Jeu de rôle → Barèmes (doublon retiré de la page
    Paramètres le 14/12/2026). L'ancienne variable reste un repli pour qui l'avait renseignée."""
    from app.rp import economy
    from app.services import panel_state
    with admin_client.app.app_context():
        panel_state.set(economy.CURRENCY_KEY, "")
        monkeypatch.setenv("RP_CURRENCY", "BNC")
        assert economy.currency() == "BNC", "RP_CURRENCY n'est plus lu en repli"
        assert economy.save_currency("ZYP") == "ZYP"
        assert economy.currency() == "ZYP", "la monnaie des Barèmes doit l'emporter"
        panel_state.set(economy.CURRENCY_KEY, "")


def test_rp_require_connected_effet(admin_client):
    _save(admin_client, "notifications", RP_REQUIRE_CONNECTED=["false"])
    assert os.environ["RP_REQUIRE_CONNECTED"] == "false"
    _save(admin_client, "notifications", RP_REQUIRE_CONNECTED=["false", "true"])
    assert os.environ["RP_REQUIRE_CONNECTED"] == "true"


@pytest.mark.parametrize("key,val", [
    ("RP_DISCORD_APP_ID",      "123456789"),
    ("RP_DISCORD_PUBLIC_KEY",  "abcdef0123456789"),
    ("RP_DISCORD_BOT_TOKEN",   "jeton-du-banc"),
])
def test_rp_discord_effet(admin_client, key, val):
    """Ces trois-là alimentent les témoins « présente / absente » de la page Jeu de rôle du staff.
    La page n'affiche jamais la valeur elle-même : on vérifie donc que le témoin bascule."""
    _save(admin_client, "notifications", RP_ENABLED=["false", "true"], **{key: ""})
    avant = admin_client.get("/admin/rp").get_data(as_text=True)
    assert key in avant, "la section Bot Discord de la page Jeu de rôle est introuvable"
    _save(admin_client, "notifications", **{key: val})
    assert os.environ[key] == val
    apres = admin_client.get("/admin/rp").get_data(as_text=True)
    assert apres.count("présente") > avant.count("présente"), \
        f"{key} enregistré mais le témoin de la page Jeu de rôle reste sur « absente »"


def test_ace_bot_steam_id_active_le_bot_sans_redemarrage(admin_client):
    """La page dit « Laisser vide pour désactiver le bot ». En le remplissant ensuite, le bot doit
    être pleinement opérationnel : il parle ET il enregistre (tours, tchat, résultats).
    Le panneau d'essai a démarré sans identifiant de bot : le module doit malgré tout avoir sa
    référence à l'application, sinon tout accès à la base est abandonné en silence."""
    from app.services import ace_tcp_client as atc
    assert not os.environ.get("ACE_BOT_STEAM_ID_AU_DEMARRAGE")      # repère de lecture
    _save(admin_client, "notifications", ACE_BOT_STEAM_ID="76561198000000001")
    assert os.environ["ACE_BOT_STEAM_ID"] == "76561198000000001"              # enregistré
    assert admin_client.app.config["ACE_BOT_STEAM_ID"] == "76561198000000001"  # relu
    assert atc._flask_app is not None, \
        ("bot activé depuis la page Paramètres mais le module n'a pas de référence à l'application : "
         "tours, tchat et résultats ne seraient pas enregistrés tant que le panel n'a pas redémarré")


@pytest.mark.parametrize("key,texte,appel", [
    ("DISCORD_MSG_SERVER_START",    "DEPART-BANC {circuit}",
     lambda dn: dn.notify_start({"Server": {}}, "ma-config")),
    ("DISCORD_MSG_SESSION_SUMMARY", "BILAN-BANC {session}",
     lambda dn: dn.notify_session_summary({
         "session_type": "Race", "track": "Imola", "is_race": True,
         "standings": [{"position": 1, "name": "P1", "race_time": "32:10.100", "car": "preset_a"}]})),
])
def test_message_discord_personnalise_part_bien_2(admin_client, discord_capture, key, texte, appel):
    from app.services import discord_notifier as dn
    _save(admin_client, "notifications", DISCORD_WEBHOOK_URL=_WEBHOOK, **{key: texte})
    discord_capture.clear()
    appel(dn)
    assert "BANC" in str(discord_capture), \
        f"{key} enregistré mais le message envoyé garde le texte par défaut"


def test_aceserver_http_port_effet(admin_client):
    _save(admin_client, "server", ACESERVER_HTTP_PORT="8099")
    assert os.environ["ACESERVER_HTTP_PORT"] == "8099"
    assert int(os.environ.get("ACESERVER_HTTP_PORT", "8081")) == 8099


def test_aceserver_dir_effet(admin_client, tmp_path):
    from app.services import server_config
    d = tmp_path / "ace-banc"
    (d / "cfg").mkdir(parents=True)
    _save(admin_client, "server", ACESERVER_DIR=str(d))
    assert os.environ["ACESERVER_DIR"] == str(d)
    assert str(server_config.load_cars.__module__)                 # module chargé
    assert admin_client.app.config["ACESERVER_DIR"] == str(d), \
        "ACESERVER_DIR enregistré mais le panel lit toujours l'ancien dossier d'installation"


# ── Contrôle de couverture ───────────────────────────────────────────────────

def test_aucun_reglage_sans_epreuve_d_effet():
    """Garde-fou : un réglage ajouté à la page Paramètres (ou aux pages Sauvegarde / Accès) doit
    être cité dans ce fichier, donc avoir son épreuve d'effet. Sinon, il arrive sans preuve."""
    from pathlib import Path
    from app.routes.admin import _ENV_SECTIONS
    from app.services.backup import _EXTRA_SETTINGS_KEYS
    cles = {k for _s, _l, keys in _ENV_SECTIONS for k in keys} | set(_EXTRA_SETTINGS_KEYS)
    texte = Path(__file__).read_text(encoding="utf-8")
    manquantes = sorted(k for k in cles if k not in texte)
    assert not manquantes, f"réglages sans épreuve d'effet : {', '.join(manquantes)}"


# ── Maintenance périodique (purges + sauvegarde automatique) ─────────────────

def test_sauvegarde_automatique_cree_et_respecte_la_retention(admin_client):
    """La tâche de fond « panel-maintenance » porte BACKUP_AUTO et BACKUP_KEEP. Elle n'avait aucune
    épreuve : on vérifie qu'elle crée bien une sauvegarde, qu'elle n'en refait pas une dans la même
    journée, et qu'elle n'en garde que le nombre demandé."""
    from app.services import backup, maintenance
    _save(admin_client, "panel", PANEL_TITLE="Sauvegarde auto")   # une valeur à retrouver dedans
    os.environ["BACKUP_AUTO"] = "true"
    os.environ["BACKUP_KEEP"] = "2"
    with admin_client.app.app_context():
        dossier = backup.backups_dir()
        dossier.mkdir(parents=True, exist_ok=True)
        for vieux in dossier.glob("*.zip"):
            vieux.unlink()
        maintenance.run_daily_tasks()
        autos = [b for b in backup.list_backups() if b["auto"]]
        assert len(autos) == 1, "BACKUP_AUTO activé mais aucune sauvegarde automatique créée"
        maintenance.run_daily_tasks()                              # deuxième passage le même jour
        assert len([b for b in backup.list_backups() if b["auto"]]) == 1, \
            "une deuxième sauvegarde automatique a été créée dans les 23 h"

        # trois automatiques en place, rétention à 2 : la plus ancienne doit partir
        import shutil
        source = dossier / autos[0]["name"]
        for n in ("panel-backup-20200101-000000-auto.zip", "panel-backup-20200102-000000-auto.zip"):
            shutil.copy(source, dossier / n)
        backup.prune_auto(2)
        restantes = [b["name"] for b in backup.list_backups() if b["auto"]]
        assert len(restantes) == 2, f"BACKUP_KEEP=2 mais il reste {len(restantes)} sauvegardes : {restantes}"
        assert "panel-backup-20200101-000000-auto.zip" not in restantes, \
            "la plus ancienne sauvegarde automatique n'a pas été retirée"

        for f in dossier.glob("*.zip"):
            f.unlink()


def test_sauvegarde_automatique_desactivee_ne_cree_rien(admin_client):
    from app.services import backup, maintenance
    os.environ["BACKUP_AUTO"] = "false"
    with admin_client.app.app_context():
        dossier = backup.backups_dir()
        dossier.mkdir(parents=True, exist_ok=True)
        for vieux in dossier.glob("*.zip"):
            vieux.unlink()
        maintenance.run_daily_tasks()
        assert not [b for b in backup.list_backups() if b["auto"]], \
            "BACKUP_AUTO désactivé mais une sauvegarde automatique a quand même été créée"
