"""Mails dans la langue du pilote. Aucun envoi : on intercepte mailer._send."""
import re
import sqlite3
from datetime import datetime
from types import SimpleNamespace as NS

import pytest

from app.services import mailer

LANGUES = ("fr", "en", "de", "es", "it")
SUJET_RECU = {"fr": "Demande d’inscription reçue", "en": "Registration request received",
              "de": "Anmeldung eingegangen", "es": "Solicitud de inscripción recibida",
              "it": "Richiesta di iscrizione ricevuta"}


@pytest.fixture
def boite(admin_client, monkeypatch):
    """Mails « envoyés » : (destinataire, sujet, html)."""
    mailer.init({"MAIL_ADMIN": "admin@exemple.fr", "PANEL_URL": "http://panneau.test"})
    recus = []
    monkeypatch.setattr(mailer, "_send", lambda to, sujet, html: recus.append((to, sujet, html)))
    monkeypatch.setenv("DEFAULT_LOCALE", "fr")
    return recus


def _pilote(lang, nom="Bob <b>"):
    return NS(ingame_name=nom, email="bob@exemple.fr", lang=lang, created_at=datetime(2026, 12, 1, 10, 0))


EVENEMENT = NS(title="100 % Spa & co", date=datetime(2026, 12, 11, 20, 0), circuit_display="Spa", circuit="spa",
               mode_display="Practice", weather_display="Clear", password="pw")
ENVOIS = [
    lambda p: mailer.send_registration_received(p),
    lambda p: mailer.send_registration_approved(p),
    lambda p: mailer.send_registration_rejected(p),
    lambda p: mailer.send_event_registration_confirmed(p, EVENEMENT, "Ferrari"),
    lambda p: mailer.send_event_registration_rejected(p, EVENEMENT),
    lambda p: mailer.send_email_confirmation(p, "jeton"),
    lambda p: mailer.send_password_reset(p, "jeton"),
    lambda p: mailer.send_event_reminder(p, EVENEMENT, NS(car_display="", assigned_car=None)),
]


@pytest.mark.parametrize("envoi", range(len(ENVOIS)))
def test_chaque_mail_suit_la_langue_du_pilote(admin_client, boite, envoi):
    with admin_client.app.app_context():                    # comme le rappel d'événement : pas de requête
        for lang in LANGUES:
            ENVOIS[envoi](_pilote(lang))
    textes = [re.sub(r"<[^>]+>", " ", h) for _to, _s, h in boite]
    assert len({s for _t, s, _h in boite}) == 5 and len(set(textes)) == 5
    for (_to, sujet, html), lang in zip(boite, LANGUES):
        assert "Bob &lt;b&gt;" in html and "Bob <b>" not in html
        assert "|" not in re.sub(r"<[^>]+>", " ", html) and "%(" not in html + sujet
        if lang != "fr":                                    # aucun reste de français
            assert not re.search(r"Bonjour|Votre|votre|panel &mdash; cet|ou copiez|Inscription |pilote ", html)


def test_langue_inconnue_langue_du_panneau(admin_client, boite, monkeypatch):
    with admin_client.app.app_context():
        for lang in (None, "", "zz"):
            mailer.send_registration_received(_pilote(lang))
        monkeypatch.setenv("DEFAULT_LOCALE", "de")          # changé dans Paramètres, sans redémarrer
        mailer.send_registration_received(_pilote(None))
        mailer.send_new_registration(_pilote("es"))         # mail aux admins : langue du panneau
    sujets = [s for _t, s, _h in boite]
    assert all(SUJET_RECU["fr"] in s for s in sujets[:3]) and SUJET_RECU["de"] in sujets[3]
    assert "Neue Anmeldung" in sujets[4] and boite[4][0] == "admin@exemple.fr"


def test_date_et_version_texte_lisibles(admin_client, boite):
    with admin_client.app.app_context():
        mailer.send_event_registration_confirmed(_pilote("en", "D'Arc"), EVENEMENT)
    html = boite[0][2]
    assert "December 11, 2026, 20:00 UTC" in html
    texte = mailer._html_to_plain(html)
    assert "D'Arc" in texte and "100 % Spa & co" in texte and not re.search(r"&\w+;|&#", texte)


def test_langue_enregistree_a_l_inscription_et_suivie(admin_client, boite, monkeypatch):
    from app.models import Driver, DriverStatus
    from app.services import discord_notifier
    from app.services.database import db
    from app.routes import auth
    auth._bf_state.clear()
    monkeypatch.setattr(discord_notifier, "safe_notify", lambda *a, **k: None)
    app, c, pwd = admin_client.app, admin_client.app.test_client(), "Pilote-1234!"

    def lang():
        with app.app_context():
            return Driver.query.filter_by(email="langue@exemple.fr").one().lang
    c.post("/register", data={"ingame_name": "Langue", "email": "langue@exemple.fr", "password": pwd, "confirm": pwd},
           headers={"Accept-Language": "de-DE,de;q=0.9"})
    assert lang() == "de"
    assert any(SUJET_RECU["de"] in s for _t, s, _h in boite) and any("Nouvelle inscription" in s for _t, s, _h in boite)
    with app.app_context():
        Driver.query.filter_by(email="langue@exemple.fr").one().status = DriverStatus.APPROVED
        db.session.commit()
    ident = {"username": "langue@exemple.fr", "password": pwd}
    # Un autre navigateur, sans choix explicite, ne change pas la langue connue.
    c.post("/login", data=ident, headers={"Accept-Language": "it"})
    assert lang() == "de"
    c.get("/lang/es")
    assert lang() == "es"
    c.get("/lang/zz")
    assert lang() == "es"
    # Pilote d'avant la 2.11.2 : langue inconnue, prise à la première connexion.
    with app.app_context():
        Driver.query.filter_by(email="langue@exemple.fr").one().lang = None
        db.session.commit()
    app.test_client().post("/login", data=ident, headers={"Accept-Language": "it"})
    assert lang() == "it"
    with app.app_context():
        db.session.delete(Driver.query.filter_by(email="langue@exemple.fr").one())
        db.session.commit()


def test_apercu_admin_dans_toutes_les_langues(admin_client, boite):
    for lang in LANGUES:
        for key, _label in mailer.PREVIEW_TYPES:
            r = admin_client.get(f"/settings/mail-preview?type={key}", headers={"Accept-Language": lang})
            assert r.status_code == 200, (lang, key)


def test_migration_ajoute_la_langue_sans_toucher_aux_pilotes(tmp_path):
    import sqlalchemy as sa
    from app.routes.admin import _migrate_driver_email_confirmation
    p = tmp_path / "ancienne.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE driver (id INTEGER PRIMARY KEY, email VARCHAR(120), created_at DATETIME, "
                "email_confirmed_at DATETIME, email_confirm_token VARCHAR(64), "
                "email_confirm_token_expires DATETIME, session_token VARCHAR(32))")
    con.execute("INSERT INTO driver (id, email) VALUES (1, 'a@exemple.fr')")
    con.commit()
    db = NS(engine=sa.create_engine(f"sqlite:///{p}"))
    _migrate_driver_email_confirmation(db)
    _migrate_driver_email_confirmation(db)                  # deux démarrages de suite
    assert con.execute("SELECT email, email_confirmed_at, lang FROM driver").fetchall() == [("a@exemple.fr", None, None)]
    con.execute("INSERT INTO driver (email) VALUES ('b@exemple.fr')")   # retour à la 2.11.1 : elle ignore la colonne
    con.close()
