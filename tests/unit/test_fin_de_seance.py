"""Fin de séance : roulement et résumé Discord quel que soit le chemin du résultat (POST ou fichier) ;
journal d'un serveur arrêté ; message d'accueil."""
import json
import threading
import time
import types

from app.services import ace_tcp_client as bot, discord_notifier as dn, process_manager as pm, results_parser as rp
from faux_docker import Conteneur
from helpers import _session


def _ingest(client, data):
    from app.services.netutil import ingest_token
    with client.app.app_context():
        sig = ingest_token(1)
    return client.post(f"/api/results/ingest?server_id=1&sig={sig}", json=data).get_json()


def _seance(nom):
    d = _session()
    d["track_name"] = nom
    return d


def _fichier(tmp_path, d):
    p = tmp_path / "result9.json"
    p.write_text(json.dumps(d, indent=1))
    return p


def test_roulement_quand_le_fichier_arrive_avant_le_post(admin_client, monkeypatch, tmp_path, split, en_marche):
    import app.routes.api as api
    adv = []
    monkeypatch.setattr(api, "try_rotation_advance", lambda *a, **k: adv.append(a))
    split(Conteneur("ace-server"))
    en_marche(1, "a.json", "run-17")
    d = _seance("Fichier d'abord")
    with admin_client.app.app_context():
        assert rp.import_result_file(_fichier(tmp_path, d), server_id=1, config_name="a.json", run_id="run-17")
    assert _ingest(admin_client, d)["imported"] == 0 and len(adv) == 1
    en_marche(1, "b.json", "run-18")          # le roulement a eu lieu : un envoi répété n'en provoque pas un autre
    _ingest(admin_client, d)
    assert len(adv) == 1


def test_post_repete_pas_de_second_roulement(admin_client, monkeypatch, split, en_marche):
    import app.routes.api as api
    adv = []
    monkeypatch.setattr(api, "try_rotation_advance", lambda *a, **k: adv.append(a))
    split(Conteneur("ace-server"))
    en_marche(1, "a.json", "run-19")
    d = _seance("Deux envois")
    assert _ingest(admin_client, d)["imported"] == 1
    assert _ingest(admin_client, d)["imported"] == 0 and len(adv) == 1


def test_deux_declenchements_un_seul_roulement(monkeypatch, split, en_marche, tmp_path):
    """Roulement d'une seule config : le nom ne change pas, c'est le lancement (run_id) qui compte."""
    from app.services import rotation_manager as rm
    split(Conteneur("ace-server"))
    en_marche(1, "default.json", "run-20")
    rm.save_rotation({"enabled": True, "cycle": True, "configs": ["default.json"]}, 1)
    faits = []

    def rotate(container, next_cfg, auto, from_cfg="", server_id=1):
        faits.append(next_cfg)
        pm._write_state(0, next_cfg, "x", "y", True, 8081, "run-21", server_id)
    monkeypatch.setattr(pm, "_watchdog_rotate_docker", rotate)
    avant = set(threading.enumerate())
    pm.try_rotation_advance("race", "default.json", 1)
    pm.try_rotation_advance("race", "default.json", 1)
    for t in set(threading.enumerate()) - avant:
        t.join(6)
    assert faits == ["default.json"]


def test_resume_discord_envoye_une_seule_fois(admin_client, monkeypatch, tmp_path, split, en_marche):
    import app.routes.api as api
    envois = []
    monkeypatch.setenv("DISCORD_NOTIFY_SESSION_SUMMARY", "true")
    monkeypatch.setattr(api, "try_rotation_advance", lambda *a, **k: None)
    monkeypatch.setattr(dn, "safe_notify", lambda f, *a, **k: envois.append(f.__name__))
    split(Conteneur("ace-server"))
    en_marche()
    d = _seance("Resume POST")
    _ingest(admin_client, d)
    with admin_client.app.app_context():
        assert not rp.import_result_file(_fichier(tmp_path, d), server_id=1)
    assert envois.count("notify_session_summary") == 1
    d = _seance("Resume fichier")
    with admin_client.app.app_context():
        assert rp.import_result_file(_fichier(tmp_path, d), server_id=1)
    _ingest(admin_client, d)
    assert envois.count("notify_session_summary") == 2


def test_journal_d_un_serveur_arrete(split, monkeypatch, admin_client):
    """Docker referme aussitôt le journal d'un conteneur arrêté : ni boucle serrée, ni tour recompté."""
    import docker
    from app.models import LapRecord
    ligne = b"[2026-12-13 10:00:00.000] [gameplay] [info] New lap carId 00000000000000aa-00000000000000bb: 1:23.456\n"
    lectures, t0 = [], time.time()

    class K:
        status = "exited"

        def logs(self, **k):
            lectures.append(k["since"])
            return iter([ligne] if t0 >= k["since"] else [])
    monkeypatch.setattr(docker, "from_env", lambda timeout=0: types.SimpleNamespace(
        containers=types.SimpleNamespace(get=lambda n: K())))
    monkeypatch.setattr(bot, "_flask_app", admin_client.app)
    monkeypatch.setattr(bot, "_LOG_RETRY_S", 0.3)
    monkeypatch.setattr(bot, "_refresh_track_cache", lambda c, s: {"track_value": "t", "session_type": "p", "circuit": ""})
    c = bot._get_client(177)
    c["running"] = True
    c["car_id_to_sid"]["00000000000000aa-00000000000000bb"] = "765"
    c["sid_car_raw"]["765"] = "car"
    t = threading.Thread(target=bot._log_tail_docker, args=(177,), daemon=True)
    t.start()
    time.sleep(4)
    c["running"] = False
    t.join(5)
    with admin_client.app.app_context():
        assert LapRecord.query.filter_by(server_id=177).count() == 1
    assert 2 <= len(lectures) <= 15


def test_accueil_avec_accolades_inconnues(monkeypatch):
    c = bot._get_client(178)
    c.update(welcome_delay=0, msg_welcome="Salut {name}, {pseudo} {} { :)", welcome_discord="", welcome_site="")
    envois = []
    monkeypatch.setattr(bot, "send_chat", lambda t, s: envois.append(t))
    bot._send_welcome("Bob {name}", 178)
    assert envois == ["Salut Bob {name}, {pseudo} {} { :)"]
