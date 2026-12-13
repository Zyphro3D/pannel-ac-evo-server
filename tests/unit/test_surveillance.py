"""Surveillance des serveurs de jeu : plantages en boucle, mise à jour du jeu, durée de marche."""
import json
import time

import pytest

from app.services import discord_notifier as dn, overview, process_manager as pm, steam_updater as su
from faux_docker import Conteneur


class Horloge:
    """Heure du watchdog, avancée à la main (time.monotonic et le reste du module restent réels)."""

    def __init__(self, monkeypatch):
        self.t = time.time()
        vrai = time

        class _T:
            def __getattr__(self, n):
                return getattr(vrai, n)
        faux = _T()
        faux.time = lambda: self.t
        monkeypatch.setattr(pm, "time", faux)

    def __call__(self):
        return self.t


def _tour(c, sid=1):
    st = pm._read_state(sid)
    if st:
        pm._watchdog_handle_docker(c, st, sid)


def test_plantage_isole_relance_aussitot(split, en_marche, monkeypatch):
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    c.status = "exited"
    _tour(c)
    assert c.calls == ["start"]


def test_plantages_en_boucle_freines(split, en_marche, monkeypatch):
    h, recus = Horloge(monkeypatch), []
    monkeypatch.setattr(dn, "notify_crash", lambda *a, **k: recus.append(k["looping"]))
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    for _ in range(360):          # une heure, un passage toutes les 10 s, plantage immédiat à chaque fois
        c.status = "exited"
        _tour(c)
        h.t += 10
    n = c.calls.count("start")
    assert 12 <= n <= 18, n       # avant : 360
    assert recus[:4] == [False] * 4 and all(recus[4:])
    assert pm.in_crash_loop(1)


def test_fin_de_la_boucle_apres_dix_minutes_de_marche(split, en_marche, monkeypatch):
    h, verts = Horloge(monkeypatch), []
    monkeypatch.setattr(dn, "notify_crash_recovered", lambda sid, ok=True: verts.append(ok))
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    while not pm.in_crash_loop(1):
        c.status = "exited"
        _tour(c)
        h.t += 10
    while c.status != "running":
        _tour(c)
        h.t += 10
    verts.clear()
    _tour(c)
    assert verts == [] and pm.in_crash_loop(1)
    h.t += 601
    _tour(c)
    assert verts == [True] and not pm.in_crash_loop(1)


def test_relance_refusee_par_docker_est_freinee_aussi(split, en_marche, monkeypatch):
    h, recus = Horloge(monkeypatch), []
    monkeypatch.setattr(dn, "notify_crash", lambda *a, **k: recus.append(1))
    c = Conteneur("ace-server", status="exited")
    split(c)
    en_marche()
    h.t += 5000                   # tournait depuis longtemps
    c.start = lambda: (_ for _ in ()).throw(RuntimeError("refus"))
    for _ in range(360):
        _tour(c)
        h.t += 10
    assert len(recus) <= 18


def test_deux_configs_qui_plantent_ne_se_relancent_pas_sans_pause(split, en_marche, monkeypatch):
    h, lances = Horloge(monkeypatch), []
    monkeypatch.setattr(pm, "_rotation_next", lambda cfg, sid: "b.json" if cfg == "a.json" else "a.json")

    def rotate(container, next_cfg, auto, from_cfg="", server_id=1):
        lances.append(next_cfg)
        pm._write_state(0, next_cfg, "x", "y", True, 8081, f"r{len(lances)}", server_id)
    monkeypatch.setattr(pm, "_watchdog_rotate_docker", rotate)
    c = Conteneur("ace-server", status="exited")
    split(c)
    en_marche(1, "a.json")
    for _ in range(360):
        _tour(c)
        h.t += 10
    assert 12 <= len(lances) <= 18
    # fin de séance normale : roulement immédiat, sans plantage compté
    pm._crash_reset(1)
    lances.clear()
    h.t += 3600
    _tour(c)
    assert len(lances) == 1 and not pm._get_server(1)["crash_streak"]


def test_arret_demande_pendant_un_passage(split, en_marche):
    c = Conteneur("ace-server", status="exited")
    split(c)
    en_marche()
    vieux = pm._read_state(1)
    pm.stop_server(1)
    c.calls.clear()
    c.status = "exited"
    pm._watchdog_handle_docker(c, vieux, 1)
    assert c.calls == []


def test_message_discord_unique_pendant_la_boucle(monkeypatch):
    posts, edits = [], []
    monkeypatch.setattr(dn, "_resolve_url", lambda *a, **k: "https://discord.com/api/webhooks/1/x")
    monkeypatch.setattr(dn, "_post_to", lambda u, p, on_sent=None: (posts.append(p), on_sent and on_sent("42")))
    monkeypatch.setattr(dn, "_edit_message", lambda u, i, p: edits.append(p["embeds"][0]["title"]))
    dn.forget_crash(5)
    for _ in range(4):
        dn.notify_crash("x.json", server_id=5, looping=True)
    assert len(posts) == 1 and len(edits) == 3 and "boucle" in posts[0]["embeds"][0]["title"]
    dn.notify_crash_recovered(5, ok=True)
    assert edits[-1] == "✅ Ne plante plus"
    dn.notify_crash("x.json", server_id=5, looping=True)
    dn.forget_crash(5)
    assert len(posts) == 2


def test_vue_d_ensemble_annonce_la_boucle(admin_client):
    facts = {"docker": True, "exists": True, "running": True, "uptime_s": 5, "down_s": None, "exit_code": None, "oom": False}
    with admin_client.app.test_request_context():
        assert overview.classify(facts, True, True, True, 1, True, looping=True)[0] == "error"
        assert overview.classify(facts, False, True, True, 1, True, looping=True)[0] == "stopped"


def _maj(monkeypatch, tmp_path, pendant=lambda: None):
    steam = tmp_path / "steamcmd.sh"
    steam.write_text("")
    monkeypatch.setattr(su, "_ensure_steamcmd", lambda *a: iter(()))
    monkeypatch.setattr(su, "_warmup", lambda *a: iter(()))

    def script(*a, **k):
        pendant()
        yield {"type": "result", "rc": 0, "timed_out": False, "output": []}
    monkeypatch.setattr(su, "_run_script", script)
    monkeypatch.setattr(su, "_wait_game_data", lambda d: iter(()))
    return su.run_update(str(steam), str(tmp_path), "u", "", "", "1", [1])


def test_serveur_eteint_pendant_steamcmd(split, en_marche, monkeypatch, tmp_path):
    c, vus = Conteneur("ace-server"), []
    split(c)
    en_marche()

    def pendant():
        _tour(c)
        vus.append(c.status)
        vus.append(pm.start_server("x", "y", "default.json")["error"])
    list(_maj(monkeypatch, tmp_path, pendant))
    assert vus == ["exited", "game_update_running"]
    assert c.calls == ["stop", "start"] and not pm._game_update.is_set()


def test_page_fermee_pendant_la_mise_a_jour(split, en_marche, monkeypatch, tmp_path):
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    g = _maj(monkeypatch, tmp_path)
    for m in g:
        if "Lancement de SteamCMD" in m:
            break
    g.close()
    assert c.calls == ["stop", "start"] and not pm._game_update.is_set()


def test_erreur_pendant_la_mise_a_jour_leve_la_pause(split, en_marche, monkeypatch, tmp_path):
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    g = _maj(monkeypatch, tmp_path)
    monkeypatch.setattr(su, "_ensure_steamcmd", lambda *a: (_ for _ in ()).throw(OSError("disque plein")))
    with pytest.raises(OSError):
        list(g)
    assert c.calls == ["stop", "start"] and not pm._game_update.is_set()


def test_serveur_arrete_par_un_admin_pendant_la_mise_a_jour_le_reste(split, en_marche, monkeypatch, tmp_path):
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    list(_maj(monkeypatch, tmp_path, lambda: pm.stop_server(1)))
    assert "start" not in c.calls


def test_mise_a_jour_continue_sans_lecteur():
    fait, fini = [], []

    def gen():
        for i in range(3):
            fait.append(i)
            yield str(i)
    lecteur = su.detached(gen(), lambda: fini.append(1))
    assert next(lecteur) == "0"
    lecteur.close()
    fin = time.time() + 3
    while not fini and time.time() < fin:
        time.sleep(0.01)
    assert fait == [0, 1, 2] and fini == [1]


def test_duree_de_marche_apres_roulement_et_plantage(split, monkeypatch):
    h = Horloge(monkeypatch)
    c = Conteneur("ace-server")
    split(c)
    pm._write_state(0, "a.json", "", "", True, 8081, "r1", 1)
    debut = pm._read_state(1)["started_at"]
    h.t += 1
    pm._write_state(0, "b.json", "", "", True, 8081, "r2", 1)
    run = pm._read_state(1)["started_at"]
    assert run > debut
    h.t = run + 50
    pm.mark_restarted(1)
    st = json.loads(pm._state_file(1).read_text())
    assert st["started_at"] == h.t and st["run_started_at"] == run    # même lancement, relancé


def test_mise_a_jour_arrete_aussi_les_serveurs_desactives_ou_en_train_de_demarrer(split, admin_client, en_marche, monkeypatch):
    """Serveur désactivé mais encore en marche, ou dont l'état « arrêté » est encore en mémoire : SteamCMD
    écrivait ses fichiers pendant qu'il tournait."""
    from app.models import Server
    from app.services.database import db
    with admin_client.app.app_context():
        s = Server(name="off", slug="off", tcp_port=9877, udp_port=9877, http_port=9977, container_name="c-off",
                   active_config="default.json", is_enabled=False)
        db.session.add(s)
        db.session.commit()
        sid = s.id
    try:
        split(Conteneur("ace-server"), Conteneur("c-off"))
        en_marche(1)
        en_marche(sid)
        pm._is_running_cache[1] = (False, time.monotonic())
        vus = []

        def run_update(*a):
            with pm.game_update():
                vus.append(a[-1]() if callable(a[-1]) else a[-1])
            yield "fin"
        monkeypatch.setattr(su, "run_update", run_update)
        admin_client.post("/api/container/update", json={"username": "u"}).get_data()
        assert vus == [[1, sid]]
    finally:
        with admin_client.app.app_context():
            db.session.delete(db.session.get(Server, sid))
            db.session.commit()


def test_roulement_natif_impossible_relance_la_config_en_cours(monkeypatch, tmp_path):
    lances = []
    monkeypatch.setattr(pm, "_rotation_next", lambda cfg, sid: "b.json")
    monkeypatch.setattr(pm, "_rotation_load_and_build", lambda *a: None)
    monkeypatch.setattr(pm, "_launch", lambda exe, sc, sd, sid, cfg: lances.append(cfg))
    etat = {"pid": 0, "config": "a.json", "auto_restart": True, "run_id": "r", "started_at": time.time() - 900}
    pm._watchdog_handle_native({"exe_path": str(tmp_path / "x.exe")}, etat, 77)
    assert lances == ["a.json"]


def test_demarrage_demande_efface_l_alerte_de_boucle(split, en_marche, admin_client):
    """Serveur relancé à la main après une boucle : il restait affiché « Plante en boucle » dix minutes."""
    from app.models import Server
    from app.services.database import db
    c = Conteneur("ace-server")
    split(c)
    en_marche()
    pm._get_server(1)["crash_times"].extend([time.time()] * 5)
    with admin_client.app.test_request_context():
        srv = db.session.get(Server, 1)
        assert overview._server_row(srv, {})["status"] == "error"
        pm._write_state(0, "default.json", "x", "y", True, 8081, "autre lancement", 1)
        ligne = overview._server_row(srv, {})
    assert "boucle" not in ligne["reason"] and ligne["crashes_24h"] == 5
