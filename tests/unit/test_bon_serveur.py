"""Le bon serveur et la bonne config : serveur réactivé, supprimé, redémarrage, roulement, Docker qui refuse."""
import json
from pathlib import Path

import pytest

from app.services import process_manager as pm, rotation_manager as rm
from faux_docker import Conteneur


@pytest.fixture
def serveur(admin_client):
    """Crée un serveur en base et le retire à la fin."""
    from app.models import Server
    from app.services.database import db
    crees = []

    def make(slug, enabled=True):
        with admin_client.app.app_context():
            n = 9800 + len(crees)
            s = Server(name=slug, slug=slug, tcp_port=n, udp_port=n, http_port=n + 100, container_name=f"c-{slug}",
                       active_config="default.json", is_enabled=enabled)
            db.session.add(s)
            db.session.commit()
            crees.append(slug)
            return s.id
    yield make
    with admin_client.app.app_context():
        for s in Server.query.filter(Server.slug.in_(crees)).all():
            pm.stop_watchdog(s.id)
            db.session.delete(s)
        db.session.commit()


@pytest.fixture
def configs(admin_client, split):
    """Écrit des configs valides, et les retire à la fin."""
    d = Path(admin_client.app.config["CONFIGS_DIR"])
    faites = []

    def make(*noms):
        for n in noms:
            (d / n).write_text((d / "default.json").read_text())
            faites.append(n)
        return d
    yield make
    rm.save_rotation({}, 1)
    for n in faites:
        (d / n).unlink(missing_ok=True)


def test_serveur_reactive_ses_boutons_agissent_sur_lui(split, admin_client, serveur):
    sid = serveur("reactive", enabled=False)
    c1, c3 = Conteneur("ace-server"), Conteneur("c-reactive")
    split(c1, c3)
    admin_client.post(f"/servers/{sid}/toggle")
    assert pm._get_server(sid)["container_name"] == "c-reactive"
    assert pm._get_server(sid)["watchdog_thread"].is_alive()
    assert admin_client.post(f"/api/servers/{sid}/stop").get_json()["ok"]
    assert c1.calls == [] and c3.calls == ["stop"]


def test_serveur_jamais_enregistre_ne_retombe_pas_sur_le_serveur_1(split, admin_client, serveur):
    sid = serveur("inconnu", enabled=False)
    c1 = Conteneur("ace-server")
    split(c1)
    with admin_client.app.app_context():
        assert pm._container_name(sid) == "c-inconnu"
        assert pm._get_aceserver_container(sid) is None
        assert pm._get_aceserver_container(987654) is None        # serveur inexistant
        pm.stop_server(sid)
    assert c1.calls == []


def test_suppression_efface_l_etat(split, admin_client, serveur, en_marche):
    sid = serveur("efface")
    split(Conteneur("c-efface"), Conteneur("ace-server"))
    en_marche(sid)
    en_marche(1)
    admin_client.post(f"/servers/{sid}/delete")
    assert not pm._state_file(sid).exists() and not pm._launch_config_path(sid).exists()
    assert sid not in pm._servers and pm._state_file(1).exists()


def test_docker_refuse_l_arret(split, admin_client, en_marche):
    c = Conteneur("ace-server", boom=RuntimeError("proxy Docker coupé"))
    split(c)
    en_marche()
    r = admin_client.post("/api/server/stop").get_json()
    assert not r["ok"] and "Docker" in r["detail"]
    pm._is_running_cache.clear()
    assert pm.is_running(1) and pm._read_state(1)["config"] == "default.json"


def test_docker_injoignable_n_est_pas_un_arret_reussi(split, en_marche, monkeypatch):
    split()
    en_marche()
    monkeypatch.setattr(pm, "_get_docker_client", lambda: (_ for _ in ()).throw(ConnectionError("coupé")))
    assert pm.stop_server(1) == {"ok": False, "error": "docker_stop_failed"}
    assert pm._launch_config_path(1).exists() and pm._state_file(1).exists()


def test_conteneur_disparu_arret_accepte(split, en_marche):
    split()
    en_marche()
    assert pm.stop_server(1)["ok"] and not pm._state_file(1).exists()


BOUTONS = ["/api/server/restart", "/api/servers/1/restart", "/api/container/restart"]


@pytest.mark.parametrize("url", BOUTONS)
def test_trois_boutons_config_valide(split, admin_client, en_marche, url):
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    avant = pm._read_state(1)["run_id"]
    assert admin_client.post(url, json={}).get_json()["ok"]
    assert c.calls == ["stop", "start"]
    st = pm._read_state(1)
    assert st["config"] == "default.json" and st["run_id"] != avant


@pytest.mark.parametrize("url", BOUTONS + ["/api/server/start"])
def test_config_illisible_le_serveur_continue(split, admin_client, configs, en_marche, url):
    d = configs("casse.json")
    admin_client.post("/api/configs/select", json={"name": "casse.json"})
    (d / "casse.json").write_text("{ pas du json")
    c = Conteneur("ace-server")
    split(c)
    en_marche(1, "default.json" if url.startswith("/api/server/") else "casse.json")
    r = admin_client.post(url, json={}).get_json()
    admin_client.post("/api/configs/select", json={"name": "default.json"})
    assert not r["ok"] and c.calls == []


def test_redemarrage_refuse_par_docker_ne_lance_rien(split, admin_client, en_marche):
    c = Conteneur("ace-server", boom=RuntimeError("refus"))
    split(c)
    en_marche()
    assert not admin_client.post("/api/server/restart", json={}).get_json()["ok"]
    assert c.calls == [] and pm._read_state(1)["run_id"] == "run"


def test_demarrage_du_roulement_config_illisible(split, admin_client, configs, en_marche):
    d = configs("a.json")
    rm.save_rotation({"enabled": True, "cycle": True, "configs": ["a.json"]}, 1)
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    (d / "a.json").write_text("{")
    assert not admin_client.post("/api/rotation/start", json={}).get_json()["ok"] and c.calls == []
    configs("a.json")
    assert admin_client.post("/api/rotation/start", json={}).get_json()["ok"] and c.calls == ["stop", "start"]


def test_renommer_et_supprimer_suivent_dans_le_roulement(split, admin_client, configs, en_marche):
    d = configs("a.json", "b.json", "c.json", "b2.json", "a2.json")
    (d / "b2.json").unlink()
    (d / "a2.json").unlink()
    split(Conteneur("ace-server"))
    rm.save_rotation({"enabled": True, "cycle": True, "configs": ["a.json", "b.json", "c.json"]}, 1)
    en_marche(1, "a.json")
    (d / "server-1").mkdir(exist_ok=True)
    (d / "server-1" / "a.json").write_text("{}")
    assert admin_client.post("/api/configs/rename", json={"old_name": "b.json", "new_name": "b2.json"}).get_json()["ok"]
    assert admin_client.post("/api/configs/rename", json={"old_name": "a.json", "new_name": "a2.json"}).get_json()["ok"]
    assert admin_client.post("/api/configs/delete", json={"name": "c.json"}).get_json()["ok"]
    assert rm.get_rotation(1)["configs"] == ["a2.json", "b2.json"]
    assert pm._read_state(1)["config"] == "a2.json" and (d / "server-1" / "a2.json").exists()
    assert rm.get_next_config("a2.json", 1) == "b2.json"


def test_config_disparue_le_roulement_passe_au_suivant(split, configs):
    d = configs("a.json", "b.json", "c.json")
    rm.save_rotation({"enabled": True, "cycle": False, "configs": ["a.json", "b.json", "c.json"]}, 1)
    (d / "b.json").unlink()
    assert rm.get_next_config("a.json", 1) == "c.json"
    (d / "c.json").write_text("{")
    assert rm.get_next_config("a.json", 1) is None            # plus rien de lançable : relance de la config en cours


def test_config_suivante_refusee_on_relance_celle_en_cours(split, configs, en_marche, monkeypatch):
    configs("a.json", "b.json")
    rm.save_rotation({"enabled": True, "cycle": True, "configs": ["a.json", "b.json"]}, 1)
    monkeypatch.setattr(pm, "_rotation_load_and_build", lambda *a: None)
    c = Conteneur("ace-server", status="exited")
    split(c)
    en_marche(1, "a.json")
    pm._watchdog_handle_docker(c, pm._read_state(1), 1)
    assert c.calls == ["start"] and pm._read_state(1)["config"] == "a.json"


def test_vue_d_ensemble_propose_la_config_ouverte(split, admin_client, configs, en_marche):
    configs("autre.json")
    split(Conteneur("ace-server"))
    en_marche()
    assert "ov-restart-active-1" not in admin_client.get("/admin/overview").get_data(as_text=True)
    admin_client.post("/api/configs/select", json={"name": "autre.json"})
    page = admin_client.get("/admin/overview").get_data(as_text=True)
    assert "ov-restart-active-1" in page and "« autre »" in page
    c = Conteneur("ace-server")
    split(c)
    assert admin_client.post("/api/servers/1/restart", json={"use_active": True}).get_json()["ok"]
    admin_client.post("/api/configs/select", json={"name": "default.json"})
    assert pm._read_state(1)["config"] == "autre.json"
    assert json.loads(pm._launch_config_path(1).read_text())["serverconfig"]


def test_numero_d_un_serveur_supprime_jamais_redonne(split, admin_client, serveur, monkeypatch):
    """Ses anciens résultats (et bannissements, tours, événements) allaient au serveur créé ensuite."""
    from app.models import Server, SessionResult
    from app.services import server_docker
    from app.services.database import db
    monkeypatch.setattr(server_docker, "create_server_container", lambda srv: {"ok": True})
    monkeypatch.setattr(server_docker, "remove_server_container", lambda name: None)
    monkeypatch.setattr(server_docker, "sync_compose_override", lambda: None)
    split(Conteneur("ace-server"))
    ancien = serveur("ancien")
    with admin_client.app.app_context():
        r = SessionResult(raw_json="{}", server_id=ancien)
        db.session.add(r)
        db.session.commit()
        rid = r.id
    admin_client.post(f"/servers/{ancien}/delete")
    admin_client.post("/servers/create", data={"name": "Nouveau", "tcp_port": "9895", "http_port": "9995"})
    with admin_client.app.app_context():
        nouveau = Server.query.filter_by(name="Nouveau").one()
        nid = nouveau.id
        pm.stop_watchdog(nid)
        db.session.delete(nouveau)
        db.session.delete(db.session.get(SessionResult, rid))
        db.session.commit()
    assert nid > ancien
