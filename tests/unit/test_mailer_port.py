"""Vécu en production (25/11) : settings.json garde « 465 » en texte ; « port == 465 » échouait et le
panel parlait SMTP en clair sur le port SSL d'OVH → délai dépassé sur tous les envois."""
from app.services import mailer


def test_port_texte_converti():
    mailer.init({"MAIL_PORT": "465", "MAIL_USE_TLS": "false"})
    assert mailer._cfg["port"] == 465 and mailer._cfg["use_tls"] is False


def test_port_ssl_utilise_smtp_ssl(monkeypatch):
    used = []
    class Fake:
        def __init__(self, host, port, timeout=0, context=None): used.append((type(self).__name__, port))
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, *a): pass
        def sendmail(self, *a): pass
        def starttls(self, context=None): used.append("starttls")
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", type("SMTP_SSL", (Fake,), {}))
    monkeypatch.setattr(mailer.smtplib, "SMTP", type("SMTP", (Fake,), {}))
    mailer.init({"MAIL_SERVER": "smtp.example", "MAIL_PORT": "465", "MAIL_USERNAME": "u", "MAIL_FROM": "a@example.org"})
    mailer._smtp_send(mailer._build_msg("b@example.org", "s", "<p>x</p>"), "b@example.org")
    assert used == [("SMTP_SSL", 465)]


def test_port_invalide_repli_587():
    mailer.init({"MAIL_PORT": "abc"})
    assert mailer._cfg["port"] == 587


def test_reglages_mail_enregistres_appliques_sans_redemarrage(admin_client, monkeypatch):
    """Le bouton de test répondait « non configuré » juste après l'enregistrement (13/12)."""
    from app.routes import admin
    monkeypatch.setattr(admin, "_write_env_file", lambda v: None)
    for k in ("MAIL_SERVER", "MAIL_PORT", "MAIL_USERNAME", "MAIL_ADMIN"):      # remis après le test
        monkeypatch.setenv(k, "")
        monkeypatch.setitem(admin_client.application.config, k, "")
    mailer.init({})
    r = admin_client.post("/settings", data={"_tab": "notifications", "MAIL_SERVER": "smtp.example",
                                                  "MAIL_PORT": "465", "MAIL_USERNAME": "u", "MAIL_ADMIN": "a@example.org"})
    assert r.status_code in (200, 302)
    assert (mailer._cfg["server"], mailer._cfg["port"], mailer._cfg["username"]) == ("smtp.example", 465, "u")


def _enregistre(admin_client, monkeypatch, **champs):
    """Valeurs écrites par l'enregistrement d'un formulaire de l'onglet Notifications."""
    from app.routes import admin
    ecrit = {}
    monkeypatch.setattr(admin, "_write_env_file", ecrit.update)
    for k in champs:
        monkeypatch.setenv(k, "")
        monkeypatch.setitem(admin_client.application.config, k, "")
    for k in admin._CHECKBOXES:
        monkeypatch.setenv(k, "true")
        monkeypatch.setitem(admin_client.application.config, k, True)
    admin_client.post("/settings", data={"_tab": "notifications", **champs})
    return ecrit


def test_un_formulaire_ne_decoche_pas_les_cases_des_autres(admin_client, monkeypatch):
    """L'onglet Notifications a six formulaires : enregistrer Discord coupait le TLS des mails et le RP."""
    assert _enregistre(admin_client, monkeypatch, DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/1/x") == {
        "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/1/x"}


def test_case_decochee_enregistree_par_son_formulaire(admin_client, monkeypatch):
    assert _enregistre(admin_client, monkeypatch, MAIL_USE_TLS="false") == {"MAIL_USE_TLS": "false"}


def test_chaque_case_des_parametres_envoie_false_quand_elle_est_decochee(admin_client, monkeypatch):
    """Sans le champ caché « false », une case décochée ne serait jamais enregistrée."""
    import re
    from app.routes import admin
    from app.services import server_settings
    ecrans = ("app", "sec", "maint", "env", "srv", "ent", "bot", "dis", "mail", "rp")
    html = "".join(admin_client.get(f"/settings?tab={t}").get_data(as_text=True) for t in ecrans)
    for k in admin._CHECKBOXES:
        # Un réglage propre au serveur est posté sous « ps_<clé> » (modèle par serveur).
        nom = f"ps_{k}" if k in server_settings.PER_SERVER_KEYS else k
        assert re.search(rf'type="hidden" name="{nom}" value="false"', html), k
