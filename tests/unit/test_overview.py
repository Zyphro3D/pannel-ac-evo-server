"""Vue d'ensemble : état de chaque serveur, total des joueurs sans le bot, actions par serveur."""
import io
import json
import time

import pytest

BASE = {"docker": True, "exists": True, "running": True, "uptime_s": 900, "down_s": None, "exit_code": None, "oom": False}
OFF = {**BASE, "running": False, "uptime_s": None, "down_s": 300, "exit_code": 3}


@pytest.mark.parametrize("facts, wanted, auto, responds, crashes, listed, attendu", [
    (BASE, True, True, True, 0, True, "ok"),
    (BASE, True, True, True, 0, None, "ok"),                          # journal muet sur Kunos : pas d'alerte
    (BASE, True, True, True, 0, False, "warning"),
    (BASE, True, True, False, 0, True, "error"),                      # conteneur en marche, jeu figé
    ({**BASE, "uptime_s": 20}, True, True, False, 0, None, "starting"),
    ({**BASE, "uptime_s": 20}, True, True, False, 3, None, "error"),  # plante en boucle
    (OFF, False, False, False, 0, None, "stopped"),                   # arrêt volontaire
    (OFF, True, False, False, 0, None, "error"),
    ({**OFF, "down_s": 5}, True, True, False, 0, None, "starting"),   # le watchdog va le relancer
    ({**OFF, "down_s": 5}, True, False, False, 0, None, "error"),
    ({**OFF, "exists": False}, False, False, False, 0, None, "error"),
    ({**OFF, "docker": False}, False, False, False, 0, None, "error"),
])
def test_etat(admin_client, facts, wanted, auto, responds, crashes, listed, attendu):
    from app.services import overview
    with admin_client.app.test_request_context("/"):
        etat, raison = overview.classify(facts, wanted, auto, responds, crashes, listed)
    assert etat == attendu
    assert bool(raison) == (etat not in ("ok", "stopped"))


def test_journal_bruit_normal_ignore_et_coupure_kunos():
    from app.services.overview import scan_log
    ok = "[t] [network] [info] Outbound msg to backend: type.googleapis.com/BackendHeartbeat (Success: true)"
    bruit = ("[t] [messages] [error] ServerEngineChannel: doesn't implement message handler for message X\n"
             "[t] [network] [error] TCP socket 'sok_A' RECV error detected 0\n")
    coupure = "[t] [network] [error] VSERVER Error Invalid HTTP status."
    assert scan_log(bruit)["listed"] is None and scan_log(bruit)["errors"] == []
    assert scan_log(f"{coupure}\n{ok}")["listed"] is True
    assert scan_log(f"{ok}\n{coupure}")["listed"] is False
    assert scan_log(f"{bruit}[t] [server] [error] seasondefinition invalide\n")["errors"] == \
        ["[t] [server] [error] seasondefinition invalide"]


@pytest.mark.parametrize("bot, clients, attendu", [(True, 1, 0), (True, 3, 2), (True, 0, 0), (False, 1, 1)])
def test_le_bot_ne_compte_pas_comme_joueur(monkeypatch, bot, clients, attendu):
    from app.services import ace_tcp_client, process_manager as pm
    monkeypatch.setattr(ace_tcp_client, "is_connected", lambda sid: bot)
    monkeypatch.setattr(pm.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(json.dumps({"clients": clients}).encode()))
    pm._player_count_cache.pop(991, None)
    assert pm.get_player_count(991) == attendu


@pytest.fixture
def api_do_start():
    from app.routes import api
    return api._do_start      # le vrai, pris avant que deux_serveurs ne le remplace


@pytest.fixture
def deux_serveurs(admin_client, monkeypatch):
    """Deux serveurs en base ; lancement et arrêt remplacés par un enregistrement des appels."""
    from app.models import Server
    from app.routes import api
    from app.services import overview
    from app.services.database import db
    with admin_client.app.app_context():
        srv = Server(name="Essai Spa", slug="essai-spa", container_name="essai-spa", tcp_port=9790, http_port=8190,
                     active_config="ouverte.json")
        db.session.add(srv)
        db.session.commit()
        sid = srv.id
    appels = []
    monkeypatch.setattr(api, "list_configs", lambda: ["en-cours.json", "ouverte.json"])
    monkeypatch.setattr(api, "get_active_config_name", lambda server_id=None: "ouverte.json")
    monkeypatch.setattr(api, "load_config_by_name", lambda n: {"Event": {}})
    monkeypatch.setattr(api, "stop_server", lambda s: appels.append(("stop", s)) or {"ok": True})
    monkeypatch.setattr(api, "_do_start", lambda **k: appels.append(("restart" if k["restart"] else "start", k["server_id"], k["config_name"])) or {"ok": True})
    monkeypatch.setattr(api, "get_server_raw_state", lambda s: {"config": "en-cours.json", "auto_restart": True})
    yield sid, appels
    overview._action_errors.clear()
    with admin_client.app.app_context():
        db.session.delete(db.session.get(Server, sid))
        db.session.commit()


def test_redemarrer_garde_la_config_en_cours_et_le_serveur_choisi(admin_client, deux_serveurs):
    sid, appels = deux_serveurs
    with admin_client.session_transaction() as s:
        s["current_server_id"] = 1
    assert admin_client.post(f"/api/servers/{sid}/restart").get_json()["ok"]
    assert appels == [("restart", sid, "en-cours.json")]
    appels.clear()
    assert admin_client.post(f"/api/servers/{sid}/restart", json={"use_active": True}).get_json()["ok"]
    assert appels == [("restart", sid, "ouverte.json")]        # #6710 : config ouverte dans l'éditeur
    with admin_client.session_transaction() as s:
        assert s["current_server_id"] == 1


def test_config_illisible_le_serveur_reste_en_marche(admin_client, api_do_start, deux_serveurs, monkeypatch):
    from app.routes import api
    sid, appels = deux_serveurs
    monkeypatch.setattr(api, "_do_start", api_do_start)
    monkeypatch.setattr(api, "load_config_by_name", lambda n: None)
    d = admin_client.post(f"/api/servers/{sid}/restart").get_json()
    assert d["ok"] is False and d["detail"] and appels == []


def test_serveur_ou_action_inconnus(admin_client, deux_serveurs):
    assert admin_client.post("/api/servers/99999/stop").status_code == 404
    assert admin_client.post(f"/api/servers/{deux_serveurs[0]}/delete").status_code == 404
    assert deux_serveurs[1] == []


def test_visiteur_refuse(admin_client, deux_serveurs):
    anonyme = admin_client.app.test_client()
    assert anonyme.get("/admin/overview").status_code == 302
    assert anonyme.post(f"/api/servers/{deux_serveurs[0]}/stop").status_code in (302, 401, 403)
    assert deux_serveurs[1] == []


def test_page_total_et_detail(admin_client, deux_serveurs, monkeypatch):
    from app.services import ace_tcp_client, overview, process_manager as pm
    sid, _ = deux_serveurs
    monkeypatch.setattr(overview, "_container_facts", lambda srv: BASE if srv.id == sid else OFF)
    monkeypatch.setattr(pm, "get_server_raw_state", lambda s: {"config": "x.json", "started_at": time.time()} if s == sid else {})
    monkeypatch.setattr(pm, "get_player_count", lambda s: 4)
    monkeypatch.setattr(ace_tcp_client, "online_names", lambda s: ["Alice", "<b>Bob"])
    page = admin_client.get("/admin/overview?partial=1").get_data(as_text=True)
    assert '<strong class="ov-big">4</strong>' in page and "Essai Spa" in page
    assert "Alice, &lt;b&gt;Bob" in page and "<html" not in page
    assert f'id="ov-restart-{sid}"' in page and f'id="ov-start-{sid}"' not in page
    assert "<html" in admin_client.get("/admin/overview").get_data(as_text=True)


def test_lecture_docker(monkeypatch):
    import types
    import docker
    from app.services import overview, process_manager as pm
    etat = {"StartedAt": "2026-12-01T10:00:00.123Z", "FinishedAt": "2026-12-02T10:00:00.5Z", "ExitCode": 137, "OOMKilled": True}

    def get(nom):
        if nom == "absent":
            raise docker.errors.NotFound("x")
        if nom == "coupure":
            raise ConnectionError("503")
        return types.SimpleNamespace(status=nom, attrs={"State": etat})
    monkeypatch.setattr(pm, "_DEPLOY_MODE", "docker_split")
    monkeypatch.setattr(pm, "_get_docker_client", lambda: types.SimpleNamespace(containers=types.SimpleNamespace(get=get)))
    lire = lambda nom: overview._container_facts(types.SimpleNamespace(id=2, container_name=nom))
    assert lire("running")["running"] and lire("running")["uptime_s"] is not None and lire("running")["exit_code"] is None
    assert lire("exited")["oom"] and lire("exited")["exit_code"] == 137 and lire("exited")["down_s"] is not None
    assert lire("absent")["exists"] is False and lire("absent")["docker"] is True
    assert lire("coupure")["docker"] is False


def test_statistiques_24h(admin_client):
    from datetime import timedelta
    from app.models import HealthSample, _utcnow
    from app.services import overview
    from app.services.database import db
    with admin_client.app.app_context():
        for minutes, joueurs, marche, cpu in ((1500, 30, True, 1), (60, 9, True, 1), (30, 0, False, 0), (1, 2, True, 7.4), (0, 2, True, 8.4)):
            db.session.add(HealthSample(server_id=992, ts=_utcnow() - timedelta(minutes=minutes), players=joueurs,
                                        running=marche, cpu=cpu, mem_mb=300))
        db.session.commit()
        stats = overview._samples_24h()
        heures = stats[992].pop("hours")
        assert stats[992] == {"peak": 9, "availability": 75.0, "cpu": 8, "mem_mb": 300}
        assert len(heures) == 24 and max(heures[21:23]) == 9 and heures[23] == 2
        assert stats[0]["peak"] >= 9
        HealthSample.query.filter_by(server_id=992).delete()
        db.session.commit()


def test_prefixe_commun_retire_des_noms():
    from app.services.overview import short_names
    assert short_names(["Z | GT3 | Spa", "Z | Test", "Autre"]) == ["GT3 | Spa", "Test", "Autre"]
    assert short_names(["Z | GT3"]) == ["Z | GT3"]


@pytest.mark.parametrize("sid, port", [(1, 8095), (993, 8081)])
def test_port_interroge_dans_le_conteneur(monkeypatch, sid, port):
    """Un serveur ajouté publie 8083 sur la machine mais écoute sur 8081 dans son conteneur : interrogé
    sur 8083, il paraissait muet (« le jeu ne répond pas ») et son nombre de joueurs restait inconnu."""
    from app.services import process_manager as pm
    vus = []
    monkeypatch.setattr(pm, "_DEPLOY_MODE", "docker_split")
    monkeypatch.setattr(pm, "_read_state", lambda s: {"http_port": 8095})
    monkeypatch.setattr(pm.urllib.request, "urlopen", lambda url, **k: vus.append(url) or io.BytesIO(b'{"clients": 0}'))
    monkeypatch.setitem(pm._get_server(sid), "http_host", f"hote-{sid}")
    pm._player_count_cache.pop(sid, None)
    assert pm.get_player_count(sid) == 0
    pm._player_count_cache.pop(sid, None)
    assert vus[0].endswith(f":{port}/")
