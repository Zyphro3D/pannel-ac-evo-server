"""Défauts trouvés par l'audit du 08/12/2026 : retour Steam, gros envois, /join, SMTP, journal, blocage."""
import logging
import os
import socket
import ssl
import threading
from datetime import datetime, timedelta

import pytest

from app.services import mailer, netutil, steam_openid


@pytest.mark.parametrize("host, ok", [
    ("evo.example", True), ("EVO.example", True), ("pirate.example", False), ("evo.example.pirate.example", False),
    ("8.8.8.8", False), ("192.168.1.20", True), ("localhost", True), ("panel.lan", True), ("", False)])
def test_domaines_acceptes_pour_steam(admin_client, monkeypatch, host, ok):
    app = admin_client.application
    monkeypatch.setitem(app.config, "PANEL_URL", "https://evo.example")
    with app.app_context():
        assert netutil.is_panel_host(host) is ok


def test_reponse_steam_d_un_autre_domaine_refusee(admin_client, monkeypatch):
    class Valid:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"is_valid:true"
    monkeypatch.setattr(steam_openid.urllib.request, "urlopen", lambda *a, **k: Valid())
    app = admin_client.application
    monkeypatch.setitem(app.config, "PANEL_URL", "https://evo.example")

    def verify(url):
        return steam_openid.verify_callback({
            "openid.mode": "id_res", "openid.op_endpoint": steam_openid._STEAM_OPENID_URL, "openid.return_to": url,
            "openid.claimed_id": "https://steamcommunity.com/openid/id/76561190000004242"}, url)
    with app.app_context():
        assert verify("https://evo.example/join/steam/callback?state=x") == "76561190000004242"
        assert verify("https://pirate.example/join/steam/callback?state=x") is None


def _cookie(client):
    c = client.get_cookie("session")
    return f"session={c.value}"


@pytest.fixture
def port(admin_client):
    """Vrai Waitress, avec le même plafond que run.py."""
    from waitress.channel import HTTPChannel
    from waitress.server import create_server
    from app.services.upload_guard import guarded_parser
    app = admin_client.application
    channel = type("Channel", (HTTPChannel,), {"parser_class": guarded_parser(app)})
    srv = create_server(app, host="127.0.0.1", port=0, threads=1, max_request_body_size=3_200_000_000, map={})
    srv.channel_class = channel
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    yield srv.effective_port
    srv.close()


def _send_headers(port, path, cookie=""):
    """Annonce 2 Go sans les envoyer : réponse immédiate = refus avant réception, None = le serveur attend le corps."""
    with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
        s.sendall(f"POST {path} HTTP/1.1\r\nHost: localhost\r\nContent-Length: 2000000000\r\n"
                  f"{'Cookie: ' + cookie + chr(13) + chr(10) if cookie else ''}\r\n".encode())
        try:
            return s.recv(100).split(b"\r\n")[0]
        except socket.timeout:
            return None


def test_gros_envoi_reserve_aux_admins(admin_client, port):
    assert b"413" in _send_headers(port, "/mods/upload")
    assert b"413" in _send_headers(port, "/mods/upload", "session=forge")
    assert b"413" in _send_headers(port, "/login", _cookie(admin_client))
    assert _send_headers(port, "/mods/upload", _cookie(admin_client)) is None


def test_plafond_flask_selon_le_compte(admin_client):
    """Mode gunicorn : le corps arrive à Flask, qui applique lui-même le plafond."""
    from flask import request
    app = admin_client.application
    for cookie, big in (("", False), (_cookie(admin_client), True)):
        with app.test_request_context("/mods/upload", method="POST", headers={"Cookie": cookie}):
            next(f for f in app.before_request_funcs[None] if f.__name__ == "_big_body_limit")()
            assert (request.max_content_length > app.config["MAX_CONTENT_LENGTH"]) is big


@pytest.fixture
def pilote(admin_client):
    """Pilote connecté, manche demain sur le serveur 1 réservé aux inscrits."""
    from app.models import Driver, DriverStatus, Event, EventRegistration, EventStatus, Server
    from app.services.database import db
    app = admin_client.application
    with app.app_context():
        db.session.get(Server, 1).registration_required = True
        ev = Event(title="S159", date=datetime.utcnow() + timedelta(days=1), status=EventStatus.PUBLISHED, server_id=1)
        d = Driver(ingame_name="S159 Pilote", email="s159@test", status=DriverStatus.APPROVED)
        d.set_password("Pilote-159-ok")
        db.session.add_all([ev, d]); db.session.commit()
        ids = ev.id, d.id
    c = app.test_client()
    c.post("/login", data={"username": "s159@test", "password": "Pilote-159-ok"})
    yield c, *ids
    with app.app_context():
        EventRegistration.query.filter_by(event_id=ids[0]).delete()
        Event.query.filter_by(id=ids[0]).delete()
        Driver.query.filter(Driver.email.like("s159%")).delete(synchronize_session=False)
        db.session.get(Server, 1).registration_required = False
        db.session.commit()


def _reg(c, ev, d):
    from app.models import EventRegistration
    with c.application.app_context():
        r = EventRegistration.query.filter_by(event_id=ev, driver_id=d).first()
        return r and r.status


def test_pilote_refuse_ne_se_reconfirme_pas(pilote):
    from app.models import EventRegistration, RegStatus
    from app.services.database import db
    c, ev, d = pilote
    c.post("/join/1")
    assert _reg(c, ev, d) == RegStatus.CONFIRMED
    with c.application.app_context():
        EventRegistration.query.filter_by(event_id=ev).update({"status": RegStatus.REJECTED}); db.session.commit()
    c.post("/join/1")
    assert _reg(c, ev, d) == RegStatus.REJECTED


def test_join_respecte_la_confirmation_d_email(pilote, monkeypatch):
    import time
    from app.models import Driver
    monkeypatch.setenv("REQUIRE_EMAIL_CONFIRMATION", "true")
    c, ev, d = pilote
    c.post("/join/1")
    assert _reg(c, ev, d) is None
    nouveau = c.application.test_client()
    with nouveau.session_transaction() as s:
        s["join_pending"] = {"steam_id": "76561190000015900", "server_id": 1, "ts": time.time()}
    nouveau.post("/join/1/finish", data={"ingame_name": "S159 Neuf", "email": "s159-neuf@test"})
    with c.application.app_context():
        neuf = Driver.query.filter_by(email="s159-neuf@test").first().id
    assert _reg(c, ev, neuf) is None


def test_certificat_smtp_verifie():
    mailer.init({})
    assert mailer._tls_context().verify_mode == ssl.CERT_REQUIRED and mailer._tls_context().check_hostname
    mailer.init({"MAIL_TLS_VERIFY": "false"})
    assert mailer._tls_context().verify_mode == ssl.CERT_NONE


def test_identifiant_inconnu_absent_du_journal(admin_client, caplog):
    from app.routes import auth
    with caplog.at_level(logging.WARNING):
        admin_client.application.test_client().post("/login", data={"username": "MonMotDePasse!", "password": "x"})
    auth._bf_state.clear()
    assert "échec connexion" in caplog.text and "MonMotDePasse!" not in caplog.text


def test_connexion_reussie_n_efface_pas_les_echecs(pilote):
    from app.routes import auth
    auth._bf_state.clear()
    app = pilote[0].application
    for _ in range(4):
        app.test_client().post("/login", data={"username": "superadmin", "password": "faux"})
    app.test_client().post("/login", data={"username": "s159@test", "password": "Pilote-159-ok"})
    app.test_client().post("/login", data={"username": "superadmin", "password": "faux"})
    bloque = app.test_client()
    bloque.post("/login", data={"username": "superadmin", "password": os.environ["SUPERADMIN_PASSWORD"]})
    with bloque.session_transaction() as s:
        assert "_user_id" not in s
    auth._bf_state.clear()
