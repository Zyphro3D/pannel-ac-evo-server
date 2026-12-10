"""Accès aux serveurs RP : avertissement puis expulsion (guard.py), présence limitée aux serveurs cochés."""
import types

import pytest

SID, SID2, BOT = "76561190000000201", "76561190000000202", "76561190000000299"


@pytest.fixture
def g(admin_client, monkeypatch):
    from app.models import AdminAccount
    from app.rp import economy, guard, live
    from app.rp.models import CONSENT_VERSION, RpCar, RpOwnership, RpPlayer
    from app.services import ace_tcp_client as bot
    from app.services.database import db
    clock = types.SimpleNamespace(t=3e6)
    fake = types.SimpleNamespace(monotonic=lambda: clock.t, time=lambda: clock.t)
    monkeypatch.setattr(guard, "time", fake)
    monkeypatch.setattr(live, "time", fake)
    monkeypatch.setenv("RP_ENABLED", "1")
    monkeypatch.setattr(bot, "_clients", {})
    chat, cmds, pits = [], [], []
    monkeypatch.setattr(bot, "send_chat", lambda text, server_id=1, queue=True: chat.append(text) or True)
    monkeypatch.setattr(bot, "send_admin_command", lambda text, server_id=1: (pits if text.startswith("\\to_pit") else cmds).append((server_id, text)) or (True, None))
    guard._watch.clear(), guard._kicked.clear(), guard.history.clear(), live._alive.clear()
    with admin_client.app.app_context():
        for sid in (SID, SID2):
            if db.session.get(RpPlayer, sid) is None:
                db.session.add(RpPlayer(steam_id=sid, name="P", consent_version=CONSENT_VERSION, lang="en", points=12))
        RpOwnership.query.filter(RpOwnership.steam_id.in_((SID, SID2))).delete()
        db.session.commit()
        c = bot._get_client(7)
        c["steam_id"] = BOT

        def join(sid, num):
            c["join_times"][sid] = clock.t
            c["leaderboard"][sid] = dict(steam_id=sid, name="Driver" + num, num=num)
            c["num_to_sid"][num] = sid
        join(SID, "12")
        c["join_times"][BOT] = clock.t
        cfg = dict(guard.DEFAULTS, servers=[7], grace_s=180)

        def run(seconds, alive=()):
            for _ in range(int(seconds / 10)):
                clock.t += 10
                for s in alive:
                    live.mark_alive(s)
                guard.check_server(7, cfg)
        yield types.SimpleNamespace(run=run, chat=chat, cmds=cmds, pits=pits, cfg=cfg, c=c, join=join, guard=guard, economy=economy, live=live,
                                    db=db, RpCar=RpCar, RpOwnership=RpOwnership, AdminAccount=AdminAccount, mp=monkeypatch)


def test_sans_zcoach_prevenu_puis_expulse(g):
    g.run(20)
    assert g.chat == []                                  # pas pendant l'arrivée
    g.run(10)
    assert len(g.chat) == 1 and "ZCoach" in g.chat[0] and g.chat[0].isascii()
    g.run(170)
    assert g.cmds == []
    g.run(20)
    assert g.cmds == [(7, "\\kick 12")] and g.guard.history[0]["reason"] == "zcoach"
    g.run(900)
    assert len(g.cmds) == g.guard.KICK_TRIES             # kick sans effet : on n'insiste pas sans fin


def test_delai_par_defaut_30_s():
    from app.rp import guard
    assert guard.DEFAULTS["grace_s"] == 30 and guard._delay(30) == "30 s" and guard._delay(120) == "2 min"


def test_recidiviste_expulse_sans_nouveau_delai(g):
    g.run(230)
    assert g.cmds == [(7, "\\kick 12")]
    del g.c["join_times"][SID]
    g.run(10)                                            # parti
    g.join(SID, "12")
    g.run(30)                                            # revenu, toujours sans ZCoach : pas de second compte à rebours
    assert g.cmds == [(7, "\\kick 12")] * 2 and "kicked" in g.chat[-1]
    del g.c["join_times"][SID]
    g.run(10)
    g.run(g.guard.RECIDIVE_S)
    g.join(SID, "12")
    g.run(40)                                            # longtemps après : délai normal à nouveau
    assert len(g.cmds) == 2 and "ZCoach" in g.chat[-1]


def test_zcoach_allume_a_temps(g):
    g.run(100)
    g.run(600, alive=[SID])
    assert len(g.chat) == 1 and g.cmds == []


def test_numero_repris_par_un_autre_jamais_expulse(g):
    g.c["num_to_sid"]["12"] = SID2
    g.run(900)
    assert g.cmds == []


def test_panneau_coupe_personne_expulse(g):
    g.join(SID2, "13")
    g.run(60, alive=[SID, SID2])
    g.run(900)
    assert g.cmds == []


def test_un_seul_coupe_zcoach(g):
    g.join(SID2, "13")
    g.run(60, alive=[SID, SID2])
    g.run(400, alive=[SID2])
    assert {c for _, c in g.cmds} == {"\\kick 12"}


def test_voiture_pas_au_joueur(g):
    g.mp.setattr(g.economy, "enforce_ownership", lambda: True)
    g.mp.setattr(g.live, "current_car", lambda s, w: "car_x")
    known = [True]
    g.mp.setattr(g.economy, "on_catalogue", lambda k: known[0])
    g.mp.setattr(g.economy, "can_get_car", lambda s: False)
    owned = set()
    g.mp.setattr(g.economy, "owned_keys", lambda s: owned)
    g.run(400, alive=[SID])
    assert g.cmds == []                                  # débutant sans voiture accessible
    owned.add("car_y")
    known[0] = False
    g.run(400, alive=[SID])
    assert g.chat == []                                  # voiture absente de la concession (mod) : personne n'est expulsé
    known[0] = True
    g.run(40, alive=[SID])
    assert "not yours" in g.chat[-1]
    g.mp.setattr(g.live, "current_car", lambda s, w: None)   # se mettre en pause n'arrête pas le compte à rebours
    g.run(160, alive=[SID])
    assert g.cmds == [(7, "\\kick 12")]
    owned.add("car_x")
    g.mp.setattr(g.live, "current_car", lambda s, w: "car_x")
    g.run(300, alive=[SID])
    assert len(g.cmds) == 1


def test_admin_exempte_sauf_essai(g):
    a = g.AdminAccount.query.first()
    old, a.steam_id = a.steam_id, SID
    g.db.session.commit()
    try:
        g.run(400)
        assert g.cmds == []
        g.cfg["staff"] = True
        g.run(200)
        assert g.cmds == [(7, "\\kick 12")]
    finally:
        a.steam_id = old
        g.db.session.commit()


def test_reglages_et_presence_par_serveur(admin_client, monkeypatch):
    from app.models import Server
    from app.rp import adapters
    from app.services import ace_tcp_client as bot
    monkeypatch.setenv("RP_ENABLED", "1")
    c = admin_client
    with c.app.app_context():
        sid = Server.query.first().id
    d = c.post("/admin/rp/api/access", json={"servers": [sid, 9999, "x"], "car": False, "grace_s": 5}).get_json()
    assert d["access"]["servers"] == [sid] and d["access"]["car"] is False and d["access"]["grace_s"] == 30 and d["access"]["zcoach"] is True
    assert c.post("/admin/rp/api/access", json={"servers": [], "car": True, "grace_s": 180}).get_json()["access"]["servers"] == []
    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "")
    assert c.get("/admin/rp/api/access").get_json()["admin_password"] is False
    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "x")
    assert c.get("/admin/rp/api/access").get_json()["admin_password"] is True
    monkeypatch.setattr(bot, "_clients", {1: {"join_times": {SID: 1}}, 2: {"join_times": {SID2: 1}}})
    assert adapters.connected_steam_ids([1]) == {SID} and adapters.connected_steam_ids([]) == set()


def test_budget_de_depart_et_voitures_de_base(admin_client, monkeypatch):
    from app.rp import adapters, catalogue, economy, rules
    from app.rp.models import CONSENT_VERSION, RpCar
    from app.services.database import db
    with admin_client.app.app_context():
        try:
            monkeypatch.setattr(economy, "load_config", rules.config)
            budget = rules.DEFAULTS["start_budget"]
            base = dict(catalogue.CARS)[catalogue.BASE]
            assert len(base) == 5 and all(price <= budget for _, price in base)
            assert all(price > budget for klass, cars in catalogue.CARS if klass != catalogue.BASE for _, price in cars)
            keys = [adapters.car_key(label) for _, cars in catalogue.CARS for label, _ in cars]
            assert len(set(keys)) == len(keys) and "hyundaii30nhatchback" in keys
            catalogue.fill()
            db.session.flush()
            assert catalogue.fill() == 0
            new, pal = "76561190000000301", "76561190000000302"
            for s in (new, pal):
                economy.player(s, name="N", create=True).consent_version = CONSENT_VERSION
            db.session.flush()
            db.session.refresh(economy.player(new))
            assert economy.player(new).balance == budget and economy.can_get_car(new)
            assert economy.transfer(new, pal, 1) == "balance"          # le budget de départ ne se donne pas
            economy.post(new, 500, "mission")
            assert economy.transfer(new, pal, 501) == "balance" and economy.transfer(new, pal, 500) == "ok"
            car = RpCar.query.filter_by(key=adapters.car_key(base[0][0])).one()
            assert economy.buy_car(new, car.id) == "ok" and economy.owned_keys(new) == {car.key}
        finally:
            db.session.rollback()


def test_voiture_de_mod_reconnue_par_le_journal_du_serveur(g, tmp_path):
    import json
    from app.rp import adapters, catalogue
    from app.services import mod_scanner
    assert adapters.real_car(SID, "moddedcar") == "moddedcar"          # modèle pas encore lu
    g.c["sid_car_raw"][SID] = "hdc_bmw_e46_01"
    assert adapters.real_car(SID, "moddedcar") == "hdc_bmw_e46_01"
    assert adapters.real_car(SID, "toyotagr86") == "toyotagr86" and adapters.real_car(SID2, "moddedcar") == "moddedcar"
    (tmp_path / "a.kspkg").write_bytes(b"")
    (tmp_path / "a.json").write_text(json.dumps({"cars": [{"name": "preset_hdc_e46_mech_1", "display_name": "HDC - BMW M3 CSL"}]}))
    (tmp_path / "b.kspkg").write_bytes(b"")
    g.mp.setattr(mod_scanner, "preset_car_map", lambda p: {"preset_hdc_e46_mech_1": "hdc_bmw_e46_01"} if p.stem == "a" else {"x": "hdc_rx7_fd_01"})
    from flask import current_app
    g.mp.setitem(current_app.config, "MODS_DIR", str(tmp_path))
    cars = dict(catalogue.mod_cars())
    assert cars["hdc_bmw_e46_01"] == "HDC - BMW M3 CSL" and cars["hdc_rx7_fd_01"]


def test_garde_au_stand_pendant_le_delai(g):
    """pas en règle : renvoyé au stand avec l'avertissement puis toutes les TO_PIT_S, jusqu'au kick seulement."""
    g.run(30)
    assert g.pits == [(7, "\\to_pit 12")]
    g.run(60)
    assert len(g.pits) == 1 + 60 // 20                   # pas de 10 s : un renvoi tous les 2 passages (>= 15 s)
    g.run(120)
    assert g.cmds and g.cmds[0] == (7, "\\kick 12")
    n = len(g.pits)
    g.run(60)
    assert len(g.pits) == n                              # après le premier kick, plus de renvoi


def test_en_regle_jamais_renvoye_au_stand(g):
    g.run(200, alive=(SID,))
    assert g.pits == [] and g.cmds == []


def test_freeroam_pas_de_renvoi_au_stand(g):
    """freeroam : \\to_pit accepté par le serveur mais sans effet (essai T12 bis du 10/12) : jamais envoyé, le kick reste."""
    from app.rp import guard
    g.mp.setattr(guard, "_is_freeroam", lambda server_id: True)
    g.run(240)
    assert g.pits == [] and g.cmds and g.cmds[0] == (7, "\\kick 12")
