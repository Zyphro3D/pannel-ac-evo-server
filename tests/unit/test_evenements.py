"""Événements : mot de passe du serveur lancé, événement terminé ou reporté, séances à 0 minute."""
import json
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services import event_scheduler as es, process_manager as pm, server_config as sc
from faux_docker import Conteneur


def _utc(**k):
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) + timedelta(**k)


@pytest.fixture
def evenement(admin_client, monkeypatch):
    from app.models import Event
    from app.services.database import db
    monkeypatch.setattr(sc, "load_cars", lambda *a: [])
    ids = []

    def make(**k):
        champs = dict(title="E", circuit="Monza|GP|Monza|5000", mode="GameModeType_PRACTICE", practice_minutes=30,
                      qualifying_minutes=30, warmup_minutes=10, race_minutes=60, auto_launch=True, status="published")
        with admin_client.app.app_context():
            e = Event(**{**champs, **k})
            db.session.add(e)
            db.session.commit()
            ids.append(e.id)
            return e.id

    def lire(i, *champs):
        with admin_client.app.app_context():
            e = db.session.get(Event, i)
            return tuple(getattr(e, c) for c in champs)
    yield types.SimpleNamespace(make=make, lire=lire)
    with admin_client.app.app_context():
        for i in ids:
            e = db.session.get(Event, i)
            if e:
                db.session.delete(e)
        db.session.commit()


def _lancer(app, i):
    from app.models import Event
    from app.services.database import db
    with app.app_context():
        es._launch_event(app, db.session.get(Event, i), db)


def _jeu_et_bot(app):
    """Mot de passe envoyé au jeu (arguments de lancement) et lu par le bot (copie déployée)."""
    from app.services.encoder import decode_config
    jeu = decode_config(json.loads(pm._launch_config_path(1).read_text())["serverconfig"])["driver_password"]
    d = Path(app.config["CONFIGS_DIR"])
    nom = pm._read_state(1)["config"]
    bot = json.loads((d / "server-1" / nom).read_text())["Server"]["DriverPassword"]
    partage = json.loads((d / nom).read_text())["Server"]["DriverPassword"]
    return jeu, bot, partage


@pytest.mark.parametrize("propre, globale, attendu", [
    ("", "global", "global"), ("evenement", "global", "evenement"), ("evenement", "", "evenement"), ("", "", "")])
def test_mot_de_passe_identique_pour_le_jeu_et_le_bot(admin_client, split, evenement, monkeypatch, propre, globale, attendu):
    monkeypatch.setenv("SERVER_DRIVER_PASSWORD", globale)
    split(Conteneur("ace-server", status="exited"))
    i = evenement.make(date=_utc(), password=propre)
    _lancer(admin_client.app, i)
    assert evenement.lire(i, "launched") == (True,)
    jeu, bot, partage = _jeu_et_bot(admin_client.app)
    assert jeu == bot == attendu
    assert partage == propre            # le mot de passe global n'est jamais écrit dans la config partagée
    # relancé depuis le panel : même règle
    assert admin_client.post("/api/servers/1/restart", json={}).get_json()["ok"]
    assert _jeu_et_bot(admin_client.app)[:2] == (attendu, attendu)


def test_serveur_en_cours_garde_si_l_evenement_ne_peut_pas_partir(admin_client, split, evenement, en_marche, monkeypatch):
    from app.services import config_builder
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    i = evenement.make(date=_utc())
    monkeypatch.setattr(config_builder, "build_launch_args", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    _lancer(admin_client.app, i)
    assert c.calls == [] and evenement.lire(i, "launched") == (False,)


def test_pas_de_lancement_pendant_une_mise_a_jour_du_jeu(admin_client, split, evenement, en_marche):
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    i = evenement.make(date=_utc())
    with pm.game_update():
        _lancer(admin_client.app, i)
    assert c.calls == [] and pm._state_file(1).exists() and evenement.lire(i, "launched") == (False,)


def _un_tour(app, monkeypatch):
    lances, n = [], [0]
    monkeypatch.setattr(es, "_launch_event", lambda a, ev, db: lances.append(ev.id))

    def sleep(s):
        n[0] += 1
        if n[0] > 12:
            raise SystemExit
    monkeypatch.setattr(es, "time", types.SimpleNamespace(sleep=sleep, time=time.time))
    with pytest.raises(SystemExit):
        es._loop(app)
    return lances


def test_evenement_termine_pendant_l_arret_du_panel(admin_client, evenement, monkeypatch):
    fini = evenement.make(date=_utc(days=-2))
    en_cours = evenement.make(date=_utc(minutes=-10))
    assert _un_tour(admin_client.app, monkeypatch) == [en_cours]
    assert evenement.lire(fini, "status", "email_sent") == ("finished", False)


def _modifier(client, i, quand, **champs):
    local = quand.replace(tzinfo=timezone.utc).astimezone(__import__("zoneinfo").ZoneInfo("Europe/Paris"))
    client.post(f"/events/{i}/edit", data={"title": "E", "date": local.strftime("%Y-%m-%dT%H:%M"), "practice_m": "30",
                                           "circuit": "Monza|GP|Monza|5000", "auto_launch": "1", **champs})


def test_evenement_reporte_repart_de_zero(admin_client, evenement):
    from app.models import Driver, EventRegistration
    from app.services.database import db
    marques = dict(email_sent=True, discord_notified=True, launched=True)
    quand = _utc(minutes=-1).replace(second=0)
    i = evenement.make(date=quand, **marques)
    with admin_client.app.app_context():
        d = Driver(ingame_name="Reporte", email="reporte@example.org", status="approved")
        d.set_password("x" * 12)
        db.session.add(d)
        db.session.flush()
        db.session.add(EventRegistration(event_id=i, driver_id=d.id, status="confirmed", notified=True))
        db.session.commit()
    champs = ("launched", "email_sent", "discord_notified")
    _modifier(admin_client, i, quand)                    # même date : rien ne repart
    assert evenement.lire(i, *champs) == (True, True, True)
    _modifier(admin_client, i, _utc(days=7))
    assert evenement.lire(i, *champs) == (False, False, False)
    with admin_client.app.app_context():
        assert EventRegistration.query.filter_by(event_id=i).one().notified is False


def test_seances_a_zero_minute(admin_client, evenement):
    i = evenement.make(date=_utc(days=3))
    zero = {"mode": "GameModeType_RACE_WEEKEND", "practice_h": "0", "practice_m": "10", "qualifying_h": "0",
            "qualifying_m": "0", "warmup_h": "0", "warmup_m": "0", "race_h": "0", "race_m": "0"}
    _modifier(admin_client, i, _utc(days=3), **zero)
    assert evenement.lire(i, "practice_minutes", "qualifying_minutes", "warmup_minutes", "race_minutes") == (10, 0, 0, 60)
    from app.models import Event
    from app.services.database import db
    with admin_client.app.app_context():
        s = sc.build_config_from_event(db.session.get(Event, i))["Sessions"]
    assert [s[k]["Length"] for k in ("PracticeSession", "QualifyingSession", "WarmupSession", "RaceSession")] == [600, 0, 0, 3600]
    assert not s["QualifyingSession"]["IsVisible"] and s["RaceSession"]["IsVisible"]
    # hors week-end, 0 n'a pas de sens pour la seule séance ; les blocs masqués gardent leur défaut
    _modifier(admin_client, i, _utc(days=3), mode="GameModeType_PRACTICE", practice_h="0", practice_m="0")
    assert evenement.lire(i, "practice_minutes", "qualifying_minutes", "warmup_minutes") == (60, 30, 10)


def test_creation_sans_date_refusee_proprement(admin_client):
    """Un formulaire d'événement sans date (ou avec une date illisible) doit être refusé avec un
    message, pas tomber en erreur 500 : la date était avalée en silence puis violait la contrainte
    NOT NULL de la table au moment de l'enregistrement."""
    from app.models import Event
    with admin_client.app.app_context():
        avant = Event.query.count()
    r = admin_client.post("/events/create", data={"title": "Sans date", "date": ""})
    assert r.status_code < 500, f"création sans date : le panel répond {r.status_code}"
    r2 = admin_client.post("/events/create", data={"title": "Date illisible", "date": "pas-une-date"})
    assert r2.status_code < 500, f"création avec une date illisible : le panel répond {r2.status_code}"
    with admin_client.app.app_context():
        assert Event.query.count() == avant, "un événement sans date a été enregistré"


def test_creation_avec_date_valide_passe(admin_client):
    """Contre-épreuve : avec un titre et une date, l'événement est bien créé."""
    from app.models import Event
    with admin_client.app.app_context():
        avant = Event.query.count()
    r = admin_client.post("/events/create",
                          data={"title": "Essai daté", "date": "2027-01-15T20:30"},
                          follow_redirects=True)
    assert r.status_code == 200
    with admin_client.app.app_context():
        assert Event.query.count() == avant + 1
        cree = Event.query.order_by(Event.id.desc()).first()
        assert cree.title == "Essai daté" and cree.date is not None
