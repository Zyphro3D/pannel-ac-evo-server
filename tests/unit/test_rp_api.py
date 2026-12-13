"""Module RP de bout en bout dans l'application : liaison de l'agent, télémétrie, amendes, plein, achats, virements, RGPD.
Données synthétiques ; le super-admin des tests sert à la fois de joueur (Steam ID posé en base) et de staff."""

import pytest

SID = "76561190000000001"
OTHER = "76561190000000002"


class _Clock:
    """horloge du serveur simulée : le serveur date les échantillons à leur réception, les tests font donc passer le temps."""
    t = 1e6

    def monotonic(self):
        return self.t


CLOCK = _Clock()


@pytest.fixture
def rp(admin_client, monkeypatch):
    import types
    from app.rp import live
    monkeypatch.setattr(live, "time", types.SimpleNamespace(monotonic=CLOCK.monotonic))
    monkeypatch.setenv("RP_ENABLED", "1")
    monkeypatch.setenv("RP_REQUIRE_CONNECTED", "false")
    from app.rp import rules
    monkeypatch.setitem(rules.DEFAULTS, "start_budget", 0)   # soldes comptés à partir de zéro (budget testé dans test_rp_guard)
    from app.models import AdminAccount
    from app.services.database import db
    with admin_client.app.app_context():
        a = AdminAccount.query.filter_by(username="superadmin").first()
        a.steam_id = SID
        db.session.commit()
    yield admin_client
    from app.rp.models import RpPlayer
    with admin_client.app.app_context():  # base partagée entre les tests : pas de dette laissée au suivant
        p = db.session.get(RpPlayer, SID)
        if p is not None:
            p.balance = 0
            db.session.commit()


def _ctx(client):
    return client.app.app_context()


def _pair(c):
    CLOCK.t += 60  # nouveau joueur = nouvelle séance : sans ce silence, la position du test précédent ferait un « saut » facturé
    assert c.post("/rp/api/consent", json={"accept": True, "lang": "fr"}).get_json()["ok"]
    code = c.post("/rp/api/link-code").get_json()["code"]
    r = c.post("/api/rp/v1/pair", json={"code": code.lower(), "label": "PC test"})
    assert r.status_code == 200
    token = r.get_json()["token"]
    assert c.post("/api/rp/v1/pair", json={"code": code}).status_code == 403  # usage unique
    return {"Authorization": "Bearer " + token}


class _Phone:
    """réponses de télémétrie : dernier état du téléphone + tous les messages reçus en route."""
    def __init__(self):
        self.last, self.msgs = None, []

    def add(self, resp):
        self.last = resp
        if resp.status_code == 200:
            self.msgs += resp.get_json()["messages"]

    def get_json(self):
        return dict(self.last.get_json(), messages=self.msgs)


def _send(c, h, path, t0=0.0, dt=0.25, **extra):
    out, t = _Phone(), t0
    batch = []
    for x, v in path:
        s = dict(t=t, x=x, y=0, z=0, speed=v, car="Car_A", fuel=extra.get("fuel", 30), dmg=extra.get("dmg", [0] * 5))
        batch.append(s)
        t += dt
        if len(batch) == 8:
            CLOCK.t += 8 * dt
            out.add(c.post("/api/rp/v1/telemetry", json={"samples": batch}, headers=h))
            batch = []
    if batch:
        CLOCK.t += len(batch) * dt
        out.add(c.post("/api/rp/v1/telemetry", json={"samples": batch}, headers=h))
    return out, t


def test_rp_desactive_repond_404(admin_client, monkeypatch):
    monkeypatch.delenv("RP_ENABLED", raising=False)
    assert admin_client.post("/api/rp/v1/pair", json={"code": "X"}).status_code == 404
    assert admin_client.get("/rp/api/me").status_code == 404
    assert admin_client.get("/admin/rp/api/live").status_code == 404


def test_parcours_complet(rp):
    c = rp
    # sans consentement : pas de code
    assert c.get("/rp/api/me").get_json()["consented"] in (False, True)
    h = _pair(c)
    assert c.post("/api/rp/v1/telemetry", json={"samples": [{"t": 0, "x": 0, "z": 0}]},
                  headers={"Authorization": "Bearer faux"}).status_code == 401

    # zones et voiture en vente (staff)
    radar = c.post("/admin/rp/api/zones", json={"kind": "radar", "name": "Adenau", "x": 1000, "z": 0, "r": 50,
                                                "params": {"limit": 50}}).get_json()["id"]
    assert c.post("/admin/rp/api/zones", json={"kind": "radar", "name": "", "x": 0, "z": 0}).status_code == 400
    assert c.post("/admin/rp/api/zones", json={"kind": "piscine", "name": "X", "x": 0, "z": 0}).status_code == 400
    car = c.post("/admin/rp/api/cars", json={"key": "car_a", "label": "Voiture A", "price": 1000}).get_json()["id"]

    # flashé à 80 pour 50
    path = [(800 + i * 5.5, 80) for i in range(80)]
    r, t = _send(c, h, path)
    phone = r.get_json()
    assert phone["ok"] and phone["fines"]["count"] == 1 and phone["fines"]["total"] == 300 + 25 * 10  # 80 pour 50 : 25 km/h au-delà de la tolérance
    assert any("Flashé à 80" in m["text"] for m in phone["messages"])
    me = c.get("/rp/api/me").get_json()
    assert me["points"] == 12 - 3 and me["fines"][0]["detail"] == "Adenau"

    # amende impayable sans argent, puis le staff crédite, le joueur paie et achète la voiture
    fid = me["fines"][0]["id"]
    assert c.post(f"/rp/api/fines/{fid}/pay").get_json()["error"] == "balance"
    assert c.post(f"/admin/rp/api/players/{SID}/adjust", json={"amount": 2000, "note": ""}).status_code == 400
    assert c.post(f"/admin/rp/api/players/{SID}/adjust", json={"amount": 2000, "note": "cadeau de bienvenue"}).get_json()["ok"]
    assert c.post(f"/rp/api/fines/{fid}/pay").get_json()["ok"]
    assert c.post(f"/rp/api/cars/{car}/buy").get_json()["ok"]
    assert c.post(f"/rp/api/cars/{car}/buy").get_json()["error"] == "owned"
    me = c.get("/rp/api/me").get_json()
    assert me["balance"] == 2000 - 550 - 1000 and [x["label"] for x in me["cars"]] == ["Voiture A"]

    # annulation par le staff : remboursée et points rendus
    assert c.post(f"/admin/rp/api/fines/{fid}/cancel").get_json()["ok"]
    me = c.get("/rp/api/me").get_json()
    assert me["balance"] == 1000 and me["points"] == 12

    # carte du staff
    live = c.get("/admin/rp/api/live").get_json()
    assert live["players"][0]["steam_id"] == SID and live["players"][0]["car"] == "car_a"
    assert any(z["id"] == radar for z in live["zones"])

    # virement vers un joueur inconnu refusé, puis vers un joueur inscrit
    assert c.post("/rp/api/transfer", json={"to": OTHER, "amount": 100}).get_json()["error"] == "unknown"
    from app.rp.models import CONSENT_VERSION, RpPlayer
    from app.services.database import db
    with _ctx(c):
        db.session.add(RpPlayer(steam_id=OTHER, name="Autre", consent_version=CONSENT_VERSION))
        db.session.commit()
    assert c.post("/rp/api/transfer", json={"to": OTHER, "amount": 5000}).get_json()["error"] == "balance"
    assert c.post("/rp/api/transfer", json={"to": OTHER, "amount": -5}).get_json()["error"] == "amount"
    assert c.post("/rp/api/transfer", json={"to": OTHER, "amount": 250}).get_json()["ok"]
    with _ctx(c):
        assert db.session.get(RpPlayer, OTHER).balance == 250

    # RGPD : export puis suppression
    exp = c.get("/rp/api/export")
    assert exp.status_code == 200 and exp.get_json()["player"]["steam_id"] == SID
    assert len(exp.get_json()["transactions"]) >= 4
    assert c.post("/rp/api/delete", json={"confirm": "oui"}).status_code == 400
    assert c.post("/rp/api/delete", json={"confirm": "SUPPRIMER"}).get_json()["ok"]
    assert c.get("/rp/api/me").get_json()["consented"] is False
    assert c.post("/api/rp/v1/telemetry", json={"samples": [{"t": 99, "x": 0, "z": 0}]}, headers=h).status_code == 401


def test_echantillons_mal_formes_ecartes(rp):
    from app.rp.routes import clean_sample
    assert clean_sample({"t": 1, "x": float("nan"), "z": 0}) is None
    assert clean_sample({"t": 1, "x": 5e7, "z": 0}) is None
    assert clean_sample("texte") is None
    s = clean_sample({"t": 1, "x": 2, "z": 3, "speed": 9999, "dmg": [1, 2, 3, 4, 5, 6, 7], "car": "x" * 500})
    assert s["speed"] == 600 and len(s["dmg"]) == 5 and len(s["car"]) == 64


def test_remise_a_neuf_au_garage_facturee_sur_les_degats_reels_du_jeu(rp):
    """cas réel du 05/12 : 97 232 facturés, car les points de dégâts du jeu étaient pris pour des zones (0 à 1)."""
    c = rp
    h = _pair(c)
    assert c.post("/admin/rp/api/zones", json={"kind": "garage", "name": "Garage", "x": 0, "z": 0, "r": 50}).status_code == 200
    _send(c, h, [(0, 0)] * 8, dmg=[36, 9, 25, 37, 107])          # zones relevées par ZCoach après le choc
    _send(c, h, [(0, 0)] * 8, t0=2.0, dmg=[0] * 5)               # remise à neuf au stand
    me = c.get("/rp/api/me").get_json()
    assert me["balance"] == -(100 + 214 * 10)                    # forfait + 2,14 zones × 1000
    from app.rp.routes import clean_sample
    assert clean_sample({"t": 1, "x": 0, "z": 0, "dmg": [-5, 900, 0, 0, 0]})["dmg"][:2] == [0, 2]


def test_presence_exigee(rp, monkeypatch):
    c = rp
    h = _pair(c)
    monkeypatch.setenv("RP_REQUIRE_CONNECTED", "true")
    from app.rp import adapters
    monkeypatch.setattr(adapters, "connected_steam_ids", lambda servers: set())
    r = c.post("/api/rp/v1/telemetry", json={"samples": [{"t": 1, "x": 0, "z": 0}]}, headers=h)
    assert r.status_code == 409 and r.get_json()["error"] == "not_connected"
    monkeypatch.setattr(adapters, "connected_steam_ids", lambda servers: {SID})
    assert c.post("/api/rp/v1/telemetry", json={"samples": [{"t": 1, "x": 0, "z": 0}]}, headers=h).status_code == 200


def test_mission_de_livraison_payee(rp):
    c = rp
    h = _pair(c)
    from app.rp import live
    # aucune voiture en vente : le contrôle de possession ne s'applique pas (testé à part dans test_rp_engine)
    c.post("/admin/rp/api/cars", json={"key": "car_a", "label": "Voiture A", "price": 1000, "on_sale": False})
    for kind, name, x in (("pickup", "Café", 3000), ("dropoff", "Hôtel", 5000)):
        c.post("/admin/rp/api/zones", json={"kind": kind, "name": name, "x": x, "z": 0, "r": 25, "params": {"jobs": ["delivery"]}})
    live.invalidate_zones()
    assert c.post("/rp/api/available", json={"on": True}).get_json()["available"]
    r, t = _send(c, h, [(2900, 0)] * 4, t0=1000)
    phone = r.get_json()
    assert phone["mission"]["kind"] == "delivery" and phone["mission"]["state"] == "offered"
    _, t = _send(c, h, [(2950 + i * 2, 30) for i in range(25)] + [(3000, 0)] * 16, t0=t)
    CLOCK.t += 10
    r, t = _send(c, h, [(3000 + i * 6.25, 90) for i in range(321)] + [(5000, 0)] * 16, t0=t + 10)
    phone = r.get_json()
    assert any("Mission réussie" in m["text"] for m in phone["messages"])
    me = c.get("/rp/api/me").get_json()
    done = [m for m in me["missions"] if m["state"] == "done"]   # le tableau se remplit d'une nouvelle offre juste après
    assert len(done) == 1 and done[0]["paid"] > 0


def test_points_bloques_a_zero_et_permis_suspendu(rp):
    from app.rp import economy
    from app.rp.models import CONSENT_VERSION, RpMessage, RpPlayer
    from app.services.database import db
    sid = "76561190000000009"
    with rp.app.app_context():
        db.session.add(RpPlayer(steam_id=sid, name="Pressé", consent_version=CONSENT_VERSION, points=4))
        db.session.commit()
        economy.fine(sid, "speeding", 900, 6)
        economy.fine(sid, "speeding", 900, 6)
        db.session.commit()
        assert db.session.get(RpPlayer, sid).points == 0
        texts = [m.text for m in RpMessage.query.filter_by(steam_id=sid)]
        assert sum("Permis suspendu" in t for t in texts) == 1


def test_pages_rp(rp, monkeypatch):
    c = rp
    r = c.get("/rp")
    assert r.status_code == 200 and b"rp-player" in r.data and b"rp.js" in r.data
    r = c.get("/admin/rp")
    assert r.status_code == 200 and b"rp-map" in r.data
    assert c.get("/admin/rp/api/activity").get_json()["ok"]
    monkeypatch.delenv("RP_ENABLED")
    r = c.get("/admin/rp")
    assert r.status_code == 200 and b"RP_ENABLED" in r.data  # le lien du menu reste valide, la page explique l'activation
    assert c.get("/rp").status_code == 404


def test_baremes_fusionnes_et_valides(rp):
    c = rp
    c.post("/admin/rp/api/config", json={"fuel_price": 4, "tow_fee": 450})
    cfg = c.post("/admin/rp/api/config", json={"fuel_price": 5, "repair_base": -3, "speeding": [[50, 1, 1], [10, 2, "x"]]}).get_json()["config"]
    assert cfg["fuel_price"] == 5 and cfg["tow_fee"] == 450  # le réglage précédent n'est pas écrasé
    assert cfg["repair_base"] == 100                         # valeur négative ignorée
    assert cfg["speeding"] == [[20, 90, 1], [50, 300, 3], [9999, 900, 6]]  # tranche mal formée : tout le barème refusé
    cfg = c.post("/admin/rp/api/config", json={"speeding": [[50, 300, 3], [20, 90, 1]]}).get_json()["config"]
    assert cfg["speeding"] == [[20, 90, 1], [50, 300, 3]]    # remis dans l'ordre


def test_monnaie_reglee_dans_les_baremes(rp):
    c = rp
    try:
        assert c.post("/admin/rp/api/config", json={"currency": "  Euros  "}).get_json()["currency"] == "Euros"
        assert c.get("/admin/rp/api/config").get_json()["currency"] == "Euros"
        for bad in ("<b>x</b>", "beaucoup trop long", 12, "a\tb\x00"):
            assert c.post("/admin/rp/api/config", json={"currency": bad}).get_json()["currency"] == "Euros"  # refusé : inchangé
        assert c.post("/admin/rp/api/config", json={"fuel_price": 3}).get_json()["currency"] == "Euros"  # absente : inchangée
    finally:
        assert c.post("/admin/rp/api/config", json={"currency": ""}).get_json()["currency"] == "cr"  # vide : valeur par défaut


def test_triche_a_l_horloge_ne_paie_pas(rp):
    """revue du 01/11 : un agent qui avance son horloge (t + 3700) ne remet pas le plafond à zéro et ne gagne pas sans rouler."""
    c = rp
    h = _pair(c)
    from app.rp import live
    for kind, name, x in (("pickup", "Quai", 20000), ("dropoff", "Dépôt", 25000)):
        c.post("/admin/rp/api/zones", json={"kind": kind, "name": name, "x": x, "z": 0, "r": 25})
    live.invalidate_zones()
    c.post("/rp/api/available", json={"on": True})
    done_before = sum(m["state"] == "done" for m in c.get("/rp/api/me").get_json()["missions"])
    t = 50000.0
    for _ in range(5):
        for x in (20000, 20000, 25000):  # arrêt au départ puis « arrivée » 5 km plus loin, horloge de l'agent qui saute
            batch = [dict(t=t + i * 0.25, x=x, z=0, speed=0, car="car_a") for i in range(8)]
            CLOCK.t += 2
            c.post("/api/rp/v1/telemetry", json={"samples": batch}, headers=h)
            t += 3700
    me = c.get("/rp/api/me").get_json()
    assert sum(m["state"] == "done" for m in me["missions"]) == done_before  # 5 « livraisons » de 5 km en 2 s réelles : aucune payée
    assert any(x["kind"] == "tow" for x in c.get("/rp/api/export").get_json()["transactions"])  # et les téléportations sont facturées


def test_horloge_qui_recule_apres_redemarrage_du_pc(rp):
    c = rp
    h = _pair(c)
    c.post("/admin/rp/api/zones", json={"kind": "radar", "name": "Radar reboot", "x": 70000, "z": 0, "r": 50, "params": {"limit": 50}})
    from app.rp import live
    live.invalidate_zones()
    _send(c, h, [(60000 + i * 5, 70) for i in range(40)], t0=900000)  # agent démarré depuis longtemps
    r, _ = _send(c, h, [(69800 + i * 13.9, 200) for i in range(40)], t0=5)  # PC redémarré : son horloge repart de 0
    assert any("Flashé à 200" in m["text"] for m in r.get_json()["messages"])


def test_compte_gele_et_suppression_qui_garde_la_sanction(rp):
    c = rp
    c.post("/rp/api/consent", json={"accept": True})
    from app.rp import economy
    from app.rp.models import CONSENT_VERSION, RpPlayer
    from app.services.database import db
    peer = "76561190000000077"
    with c.app.app_context():
        db.session.add(RpPlayer(steam_id=peer, name="Complice", consent_version=CONSENT_VERSION))
        db.session.commit()
    c.post(f"/admin/rp/api/players/{SID}/adjust", json={"amount": 1000, "note": "test gel"})
    c.post(f"/admin/rp/api/players/{SID}/freeze", json={"on": True})
    assert c.post("/rp/api/transfer", json={"to_name": "Complice", "amount": 10}).get_json()["error"] == "frozen"
    c.post(f"/admin/rp/api/players/{SID}/freeze", json={"on": False})
    with c.app.app_context():
        economy.fine(SID, "speeding", 50, 99)  # permis à zéro
        db.session.commit()
    assert c.post("/rp/api/delete", json={"confirm": "SUPPRIMER"}).get_json()["ok"]
    c.post("/rp/api/consent", json={"accept": True})
    assert c.get("/rp/api/me").get_json()["points"] == 0  # recréer le compte ne rend pas le permis


def test_zone_mal_typee_refusee(rp):
    c = rp
    assert c.post("/admin/rp/api/zones", json={"kind": "radar", "name": "X", "x": 0, "z": 0, "params": {"limit": "abc"}}).status_code == 400
    assert c.post("/admin/rp/api/zones", json={"kind": "pickup", "name": "X", "x": 0, "z": 0, "params": {"jobs": 5}}).status_code == 400
    assert c.post("/admin/rp/api/zones", json={"kind": "radar", "name": "X", "x": 0, "z": 0, "params": {}}).status_code == 400
    assert c.post("/rp/api/transfer", json={"to": "x", "amount": 1e400}).status_code in (400, 403)


def test_chaque_bareme_a_sa_case_dans_l_onglet():
    """demande du 05/12 : l'organisateur règle tous ses montants depuis son panel, aucun ne reste figé dans le code."""
    from pathlib import Path
    from app.rp import rules
    page = (Path(__file__).resolve().parents[2] / "app/templates/rp/staff.html").read_text(encoding="utf-8")
    cfg = page.split("'cfg': {", 1)[1].split("}", 1)[0]
    assert [k for k in rules.DEFAULTS if k != "speeding" and f"'{k}'" not in cfg] == []


def test_passeport_lieux_secrets_et_peage_de_la_semaine(rp):
    """page joueur (maquette C du 05/12) : seuls les lieux tamponnés sont nommés ; carte péage des 7 derniers jours."""
    from app.rp import economy
    from app.rp.models import RpStamp, RpTransaction, RpZone
    from app.services.database import db
    c = rp
    assert c.post("/rp/api/consent", json={"accept": True, "lang": "fr"}).get_json()["ok"]
    with _ctx(c):
        zs = [RpZone(kind="landmark", name=n, x=90000.0 + i * 100, z=90000.0, r=10.0) for i, n in enumerate(("Lieu vu", "Lieu secret"))]
        toll = RpZone(kind="toll", name="Barrière test", x=95000.0, z=95000.0, r=10.0, params_json='{"price": 30}')
        db.session.add_all(zs + [toll]); db.session.commit()
        ids = [z.id for z in zs] + [toll.id]
        economy.stamp(SID, zs[0])
        economy.post(SID, -30, "toll", note="Barrière test")
        db.session.commit()
    try:
        me = c.get("/rp/api/me").get_json()
        st = me["stamps"]
        assert [p["name"] for p in st["places"]] == ["Lieu vu"] and st["count"] == 1 and st["total"] >= 2
        assert "Lieu secret" not in c.get("/rp/api/me").get_data(as_text=True)   # jamais envoyé au navigateur
        assert me["toll"]["zones"] >= 1 and me["toll"]["laps"] >= 1 and me["toll"]["paid"] >= 30
    finally:
        with _ctx(c):
            RpStamp.query.filter(RpStamp.zone_id.in_(ids)).delete(synchronize_session=False)
            RpTransaction.query.filter_by(steam_id=SID, kind="toll", note="Barrière test").delete()
            RpTransaction.query.filter_by(steam_id=SID, kind="stamp", ref="Lieu vu").delete()
            RpZone.query.filter(RpZone.id.in_(ids)).delete(synchronize_session=False)
            db.session.commit()


def test_assurance_paie_sa_part_des_reparations(rp):
    c = rp
    h = _pair(c)
    from app.rp.models import RpInsurance, RpPlayer
    from app.services.database import db
    cfg = c.post("/admin/rp/api/config", json={"insurance_premium": 300, "insurance_days": 7, "insurance_cover_pct": 150}).get_json()["config"]
    assert cfg["insurance_cover_pct"] == 80                      # plus de 100 % refusé
    assert c.post("/rp/api/insurance").get_json()["error"] == "balance"
    with _ctx(c):
        db.session.get(RpPlayer, SID).balance = 1000
        db.session.commit()
    assert c.post("/rp/api/insurance").get_json()["ok"]
    first = c.get("/rp/api/me").get_json()["insurance"]["until"]
    assert c.post("/rp/api/insurance").get_json()["ok"]          # prolongée depuis la fin en cours, pas depuis maintenant
    me = c.get("/rp/api/me").get_json()
    from datetime import datetime
    assert (datetime.fromisoformat(me["insurance"]["until"]) - datetime.fromisoformat(first)).days == 7
    assert me["balance"] == 400 and me["insurance"]["pct"] == 80
    c.post("/admin/rp/api/zones", json={"kind": "garage", "name": "Garage assurance", "x": 0, "z": 0, "r": 50})
    _send(c, h, [(0, 0)] * 8, dmg=[36, 9, 25, 37, 107])
    _send(c, h, [(0, 0)] * 8, t0=2.0, dmg=[0] * 5)
    me = c.get("/rp/api/me").get_json()
    price = 100 + 214 * 10
    assert me["balance"] == 400 - (price - price * 80 // 100)    # le joueur paie 20 %
    assert me["transactions"][0]["kind"] == "repair" and me["transactions"][0]["note"] == f"assurance −{price * 80 // 100}"
    assert c.get("/rp/api/export").get_json()["insurance"]
    c.post("/admin/rp/api/config", json={"insurance_premium": 0})
    assert c.post("/rp/api/insurance").get_json()["error"] == "off"
    c.post("/admin/rp/api/config", json={"insurance_premium": 300})
    with _ctx(c):
        RpInsurance.query.filter_by(steam_id=SID).delete()
        db.session.commit()


def test_location_compte_comme_possedee_jusqu_a_la_fin(rp):
    c = rp
    _pair(c)
    from datetime import datetime, timedelta
    from app.rp import economy
    from app.rp.models import RpPlayer, RpRental
    from app.services.database import db
    car = c.post("/admin/rp/api/cars", json={"key": "car_loc", "label": "Voiture louée", "price": 20000}).get_json()["id"]
    cfg = c.post("/admin/rp/api/config", json={"rental_pct": 5, "rental_hours": 2}).get_json()["config"]
    assert cfg["rental_pct"] == 5
    assert c.post(f"/rp/api/cars/{car}/rent").get_json()["error"] == "balance"
    with _ctx(c):
        db.session.get(RpPlayer, SID).balance = 2500
        db.session.commit()
    assert c.post(f"/rp/api/cars/{car}/rent").get_json()["ok"]
    assert c.post(f"/rp/api/cars/{car}/rent").get_json()["ok"]            # prolongée : 4 h en tout
    me = c.get("/rp/api/me").get_json()
    shop = next(x for x in me["shop"] if x["id"] == car)
    assert me["balance"] == 500 and shop["rent"] == 1000 and me["rental_hours"] == 2
    assert 3.9 < (datetime.fromisoformat(shop["rented"]) - datetime.utcnow()).total_seconds() / 3600 <= 4
    assert me["transactions"][0]["kind"] == "rental"
    with _ctx(c):
        assert "car_loc" in economy.owned_keys(SID)
        RpRental.query.filter_by(steam_id=SID, car_id=car).first().until = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        assert "car_loc" not in economy.owned_keys(SID)                     # location finie : plus à lui
    assert c.get("/rp/api/export").get_json()["rentals"]
    c.post("/admin/rp/api/config", json={"rental_pct": 0})
    assert c.post(f"/rp/api/cars/{car}/rent").get_json()["error"] == "off"
    c.post("/admin/rp/api/config", json={"rental_pct": 5})
    with _ctx(c):
        RpRental.query.filter_by(steam_id=SID).delete()
        db.session.commit()
    c.post("/admin/rp/api/cars", json={"key": "car_loc", "label": "Voiture louée", "price": 20000, "on_sale": False})


def test_credit_auto_apport_prelevement_et_gage(rp):
    c = rp
    _pair(c)
    from datetime import datetime, timedelta
    from app.rp import economy
    from app.rp.models import RpLoan, RpOwnership, RpPlayer
    from app.services.database import db
    car = c.post("/admin/rp/api/cars", json={"key": "car_cred", "label": "Voiture à crédit", "price": 20000}).get_json()["id"]
    c.post("/admin/rp/api/config", json={"credit_days": 14, "credit_down_pct": 20, "credit_rate_pct": 10, "credit_share_pct": 30})
    shop = next(x for x in c.get("/rp/api/me").get_json()["shop"] if x["id"] == car)
    assert shop["credit"] == {"down": 4000, "total": 17600, "days": 14}   # (20 000 − 4 000) + 10 %
    with _ctx(c):
        db.session.get(RpPlayer, SID).balance = 5000
        db.session.commit()
    assert c.post(f"/rp/api/cars/{car}/credit").get_json()["ok"]
    me = c.get("/rp/api/me").get_json()
    assert me["balance"] == 1000 and me["loan"]["due"] == 17600 and not me["loan"]["overdue"]
    assert c.post(f"/rp/api/cars/{car}/credit").get_json()["error"] == "owned"
    assert c.post("/rp/api/loan/repay", json={"amount": "500"}).get_json()["error"] == "amount"
    assert c.post("/rp/api/loan/repay", json={"amount": 500}).get_json()["ok"]
    with _ctx(c):
        assert economy.loan_share(SID, 10000) == 3000                     # 30 % d'une mission
        db.session.commit()
        assert "car_cred" in economy.owned_keys(SID)
        RpLoan.query.filter_by(steam_id=SID).first().deadline = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        assert "car_cred" not in economy.owned_keys(SID)                  # échéance passée : voiture gagée
    me = c.get("/rp/api/me").get_json()
    assert me["loan"]["due"] == 17600 - 500 - 3000 and me["loan"]["overdue"]
    assert c.post("/rp/api/loan/repay").get_json()["error"] == "balance"
    with _ctx(c):
        db.session.get(RpPlayer, SID).balance = 20000
        db.session.commit()
    assert c.post("/rp/api/loan/repay").get_json()["ok"]                  # tout le reste
    me = c.get("/rp/api/me").get_json()
    assert me["loan"] is None and me["balance"] == 20000 - 14100
    assert c.get("/rp/api/export").get_json()["loans"][0]["due"] == 0
    with _ctx(c):
        assert "car_cred" in economy.owned_keys(SID)                      # dégagée
        RpLoan.query.filter_by(steam_id=SID).delete()
        RpOwnership.query.filter_by(steam_id=SID, car_id=car).delete()
        db.session.commit()
    c.post("/admin/rp/api/cars", json={"key": "car_cred", "label": "Voiture à crédit", "price": 20000, "on_sale": False})


def test_saison_podium_permis_et_cloture_a_l_echeance(rp):
    c = rp
    _pair(c)
    from datetime import timedelta
    from app.rp import economy, seasons
    from app.rp.models import RpMessage, RpPlayer, RpSeason
    from app.services.database import db
    c.post("/admin/rp/api/config", json={"season_days": 30, "season_prize_1": 3000, "season_prize_2": 1500,
                                         "season_prize_3": 750, "season_reset_points": 1})
    c.post("/admin/rp/api/season/close")                           # saison neuve : rien des tests précédents
    n = c.get("/admin/rp/api/season").get_json()["season"]["number"]
    with _ctx(c):
        if db.session.get(RpPlayer, "76561190000000999") is None:
            db.session.add(RpPlayer(steam_id="76561190000000999", name="Second", consent_version=1))
        p = db.session.get(RpPlayer, SID)
        p.balance, p.points = 0, 4
        economy.post(SID, 800, "mission")
        economy.post(SID, 50, "stamp")
        economy.post(SID, 5000, "transfer")                        # un virement ne compte pas
        economy.post("76561190000000999", 300, "mission")
        db.session.commit()
    me = c.get("/rp/api/me").get_json()["season"]
    assert me["number"] == n and me["me"] == {"rank": 1, "score": 850} and [r["name"] for r in me["top"]] == [me["top"][0]["name"], "Second"]
    assert c.post("/admin/rp/api/season/close").get_json()["ok"]
    me = c.get("/rp/api/me").get_json()
    assert me["balance"] == 850 + 5000 + 3000 and me["points"] == 12  # prime du 1er, permis rendu
    assert me["season"]["number"] == n + 1 and me["season"]["me"] is None
    assert [(r["rank"], r["prize"]) for r in me["season"]["last"]["podium"]] == [(1, 3000), (2, 1500)]
    assert me["transactions"][0]["kind"] == "season"
    with _ctx(c):
        assert RpMessage.query.filter(RpMessage.steam_id == SID, RpMessage.text.like("%place 1%")).count()
        s = seasons.current()
        s.started_at -= timedelta(days=31)                         # échue : close à la requête suivante
        db.session.commit()
        seasons.tick(force=True)
        assert seasons.current().id == s.id + 1 and db.session.get(RpSeason, s.id).ended_at is not None
        assert not seasons.close(db.session.get(RpSeason, s.id))   # déjà close : rien versé deux fois
        db.session.commit()
    c.post("/admin/rp/api/config", json={"season_days": 0})
    assert c.get("/rp/api/me").get_json()["season"] is None
    c.post("/admin/rp/api/config", json={"season_days": 30})


def test_colis_lourd_lest_pose_puis_retire_et_repli_si_refuse(rp, monkeypatch):
    c = rp
    h = _pair(c)
    from app.rp import adapters, live
    from app.services import ace_tcp_client as tcp
    sent, ok = [], [True]
    monkeypatch.setattr(adapters, "car_number", lambda sid: (1, 7))
    monkeypatch.setattr(tcp, "send_admin_command", lambda cmd, server: (sent.append((cmd, server)) or ok[0], None))
    monkeypatch.setattr(live.random, "random", lambda: 0.0)               # toujours tiré en colis lourd
    plan = live.missions.plan                                            # base partagée : les zones des autres tests ne sont pas tirées
    monkeypatch.setattr(live.missions, "plan", lambda kind, zones, *a, **k: plan(kind, [z for z in zones if z.name in ("Entrepôt", "Chantier")], *a, **k))
    c.post("/admin/rp/api/cars", json={"key": "car_a", "label": "Voiture A", "price": 1000, "on_sale": False})
    for kind, name, x in (("pickup", "Entrepôt", 3000), ("dropoff", "Chantier", 5000)):
        c.post("/admin/rp/api/zones", json={"kind": kind, "name": name, "x": x, "z": 0, "r": 25, "params": {"jobs": ["delivery"]}})
    live.invalidate_zones()
    cfg = c.post("/admin/rp/api/config", json={"cargo_ballast_kg": 150, "cargo_share_pct": 100, "cargo_bonus_pct": 50}).get_json()
    assert cfg.get("error") or cfg["config"]["cargo_ballast_kg"] <= 100       # plafonné à 100 kg
    c.post("/admin/rp/api/config", json={"cargo_ballast_kg": 60, "cargo_share_pct": 100, "cargo_bonus_pct": 50, "cargo_ballast_add": 0})
    assert c.post("/rp/api/available", json={"on": True}).get_json()["available"]

    def offer(t0):
        r, t = _send(c, h, [(2900, 0)] * 4, t0=t0)
        return r.get_json(), t

    phone, t = offer(1000)
    m = phone["mission"]
    assert m["kind"] == "delivery" and m["heavy"] and m["state"] == "offered"
    assert any("Colis lourd disponible : 60 kg" in x["text"] for x in phone["messages"])
    heavy_reward = m["reward"]
    _, t = _send(c, h, [(2950 + i * 2, 30) for i in range(25)] + [(3000, 0)] * 16, t0=t)
    assert sent == [("\\ballast 7 60", 1)]                                   # lest posé au chargement
    CLOCK.t += 10
    r, t = _send(c, h, [(3000 + i * 6.25, 90) for i in range(321)] + [(5000, 0)] * 16, t0=t + 10)
    assert any("Mission réussie" in x["text"] for x in r.get_json()["messages"])
    assert sent[-1] == ("\\ballast 7 0", 1)                                  # lest retiré à la livraison
    me = c.get("/rp/api/me").get_json()
    done = [x for x in me["missions"] if x["state"] == "done"]
    assert len(done) == 1 and done[0]["kind"] == "heavy" and done[0]["paid"] > 0

    # le jeu refuse le lest : livraison normale, prime ramenée à la base
    ok[0] = False
    sent.clear()
    CLOCK.t += 600
    phone, t = offer(t + 600)
    assert phone["mission"]["heavy"]
    offered = phone["mission"]["reward"]
    r, t = _send(c, h, [(2950 + i * 2, 30) for i in range(25)] + [(3000, 0)] * 16, t0=t)
    phone = r.get_json()
    assert not phone["mission"]["heavy"] and phone["mission"]["reward"] == round(offered * 100 / 150)
    assert any("Lest indisponible" in x["text"] for x in phone["messages"])
    assert len(sent) == 1
    c.post("/admin/rp/api/config", json={"cargo_ballast_kg": 0})
    assert heavy_reward > 0


def test_role_police_donne_par_le_staff_et_carte_joueur(rp):
    c = rp
    _pair(c)
    c.post("/admin/rp/api/config", json={"police_fine_max": 800, "police_range_m": 40})
    assert c.get("/rp/api/me").get_json()["police"] is None
    assert c.post(f"/admin/rp/api/players/{SID}/role", json={"role": "pirate"}).get_json()["error"] == "role"
    assert c.post(f"/admin/rp/api/players/{SID}/role", json={"role": "police"}).get_json()["role"] == "police"
    me = c.get("/rp/api/me").get_json()
    assert me["police"] == {"fine_max": 800, "range_m": 40, "chase_m": 300}
    assert c.post("/rp/api/police/fine", json={"to_name": "personne", "amount": 100}).get_json()["error"] == "unknown"
    assert c.post("/rp/api/police/chase", json={"to_name": "personne"}).get_json() == {"ok": False, "error": "unknown"}
    page = c.get("/rp").get_data(as_text=True)
    assert 'id="rp-police"' in page and "Verbaliser" in page
    assert c.post(f"/admin/rp/api/players/{SID}/role", json={"role": None}).get_json()["role"] is None
    assert c.get("/rp/api/me").get_json()["police"] is None


def test_zcoach_agit_sur_le_compte_et_temoin(rp):
    """demande du 08/12/2026 : acheter, louer, s'assurer… depuis ZCoach (jeton de l'appareil), et témoin « ZCoach connecté » sur la page RP."""
    c = rp
    h = _pair(c)
    assert c.post("/api/rp/v1/me", headers={"Authorization": "Bearer faux"}).status_code == 401
    me = c.post("/api/rp/v1/me", headers=h).get_json()
    assert me["consented"] and "devices" not in me and "transactions" not in me and "shop" in me
    assert any(d["online"] for d in c.get("/rp/api/me").get_json()["devices"])          # ZCoach vient de parler : témoin vert
    c.post("/api/rp/v1/me", headers=h, json={"lang": "en"})                                   # messages dans la langue de ZCoach
    c.post("/api/rp/v1/me", headers=h, json={"lang": "de"})                                   # langue sans textes : ignorée
    from app.rp.models import RpPlayer as _P
    with c.application.app_context():
        assert _P.query.get(SID).lang == "en"
    car = c.post("/admin/rp/api/cars", json={"key": "car_zc", "label": "Voiture ZC", "price": 400, "on_sale": True}).get_json()["id"]
    from app.rp.models import RpPlayer
    from app.services.database import db
    with c.application.app_context():
        db.session.get(RpPlayer, SID).balance = 1000
        db.session.commit()
    act = lambda **b: c.post("/api/rp/v1/act", json=b, headers=h).get_json()
    assert act(action="pirater")["error"] == "action"
    assert act(action="buy")["error"] == "fields"
    assert act(action="buy", id=car)["ok"] and act(action="buy", id=car)["error"] == "owned"
    assert act(action="available", on=True)["ok"] and c.get("/rp/api/me").get_json()["available"]
    assert act(action="repay", amount="tout")["error"] == "amount"
    assert c.post("/api/rp/v1/act", json={"action": "buy", "id": car}).status_code == 401           # sans jeton : refusé
    assert c.post("/admin/rp/api/cars", json={"key": "car_zc", "label": "Voiture ZC", "price": 400, "on_sale": False}).get_json()["ok"]


def test_lien_jeu_de_role_dans_le_menu(rp):
    html = rp.get("/rp").get_data(as_text=True)
    assert 'href="/rp"' in html and 'id="rp-zc"' in html


def test_zcoach_lit_les_lieux_pour_sa_carte(rp):
    """demande du 11/12/2026 : la carte de ZCoach montre stations, péages, radars et lieux ; pas les zones de mission, pas les lieux coupés."""
    from app.rp.models import RpZone
    from app.services.database import db
    c = rp
    h = _pair(c)
    with _ctx(c):
        db.session.add_all([RpZone(kind="toll", name="Péage test", x=10.0, z=20.0, r=10.0, params_json='{"price": 30}'),
                            RpZone(kind="radar", name="Radar test", x=30.0, z=40.0, r=10.0),
                            RpZone(kind="pickup", name="Client caché", x=50.0, z=60.0, r=10.0),
                            RpZone(kind="station", name="Station fermée", x=70.0, z=80.0, r=10.0, enabled=False)])
        db.session.commit()
    assert c.post("/api/rp/v1/zones", headers={"Authorization": "Bearer faux"}).status_code == 401
    z = c.post("/api/rp/v1/zones", headers=h).get_json()
    names = {x["name"]: x for x in z["zones"]}
    assert z["ok"] and names["Péage test"] == {"kind": "toll", "name": "Péage test", "x": 10.0, "z": 20.0} and "Radar test" in names
    assert "Client caché" not in names and "Station fermée" not in names


def test_tableau_d_offres_accepter_refuser_et_deux_livraisons(rp, monkeypatch):
    """demande du 11/12/2026 : 3 offres au choix, accepter ou refuser depuis ZCoach, deux livraisons menées en même temps."""
    c = rp
    h = _pair(c)
    from app.rp import live, missions
    from app.rp.models import RpMission
    from app.services.database import db
    with _ctx(c):   # même joueur que les tests précédents : on part sans mission ouverte
        RpMission.query.filter(RpMission.state.in_(live.OPEN)).update({"state": "cancelled"})
        db.session.commit()
    live._sessions.clear()
    monkeypatch.setattr(live, "OFFER_EVERY_S", 0.0)
    plan = missions.plan
    monkeypatch.setattr(live.missions, "plan", lambda kind, zones, *a, **k: plan(kind, [z for z in zones if z.name in ("Dépôt", "Ferme")], *a, **k))
    c.post("/admin/rp/api/cars", json={"key": "car_a", "label": "Voiture A", "price": 1000, "on_sale": False})
    for kind, name, x in (("pickup", "Dépôt", 3000), ("dropoff", "Ferme", 5000)):
        c.post("/admin/rp/api/zones", json={"kind": kind, "name": name, "x": x, "z": 0, "r": 25, "params": {"jobs": ["delivery"]}})
    live.invalidate_zones()
    assert c.post("/rp/api/available", json={"on": True}).get_json()["available"]
    t = 1000
    for _ in range(5):
        r, t = _send(c, h, [(2900, 0)] * 4, t0=t)
    ph = r.get_json()
    offers = [m for m in ph["missions"] if m["state"] == "offered"]
    assert len(offers) == missions.MAX_OFFERS and ph["mission"]["state"] == "offered"
    act = lambda action, mid: c.post("/api/rp/v1/act", headers=h, json={"action": action, "id": mid}).get_json()
    assert act("mission_refuse", offers[0]["id"])["ok"] and not act("mission_refuse", offers[0]["id"])["ok"]   # déjà refusée
    assert act("mission_accept", 999999)["error"] == "mission"
    assert act("mission_accept", offers[1]["id"])["ok"]
    said = []
    for _ in range(2):   # une offre de plus par envoi de ZCoach
        r, t = _send(c, h, [(2900, 0)] * 4, t0=t)
        said += [m["text"] for m in r.get_json()["messages"]]
    ph = r.get_json()
    assert ph["mission"]["id"] == offers[1]["id"] and ph["mission"]["state"] == "accepted"            # le GPS guide la choisie
    assert sum(1 for m in ph["missions"] if m["state"] == "offered") == missions.MAX_OFFERS           # tableau rempli de nouveau
    assert any("Mission acceptée : va à Dépôt" in x for x in said)
    second = [m for m in ph["missions"] if m["state"] == "offered"][0]["id"]
    assert act("mission_accept", second)["ok"]                                                       # deux offres choisies
    third = [m for m in ph["missions"] if m["state"] == "offered"][1]["id"]
    assert act("mission_accept", third)["error"] == "full"                                           # pas de troisième
    r, t = _send(c, h, [(2950 + i * 2, 30) for i in range(25)] + [(3000, 0)] * 16, t0=t)
    ph = r.get_json()
    active = sorted(m["id"] for m in ph["missions"] if m["state"] == "active")
    assert active == sorted([offers[1]["id"], second])                                               # un arrêt charge les deux choisies, rien d'autre
    assert all(m["state"] == "offered" for m in ph["missions"] if m["id"] not in active)
    # retour sur le serveur (nouvelle session après IDLE_S sans données) : missions choisies ou en cours annulées (11/12/2026)
    live._sessions.clear()
    r, t = _send(c, h, [(2900, 0)] * 4, t0=t + 500)
    ph = r.get_json()
    assert not [m for m in ph["missions"] if m["state"] in ("accepted", "active")]
    assert any("Mission annulée : tu avais quitté le serveur" in m["text"] for m in ph["messages"])
    with _ctx(c):
        assert RpMission.query.filter(RpMission.id.in_(active)).filter(RpMission.state == "cancelled").count() == 2


def test_carte_du_staff_montre_les_voitures_vues_par_le_bot(rp, monkeypatch):
    from app.services import ace_tcp_client
    bot = [dict(steam_id=SID, name="Florian", x=1.0, z=2.0, speed=50.0, trail=[[1.0, 2.0]]),
           dict(steam_id="", name="#3", x=10.0, z=20.0, speed=0.0, trail=[])]
    monkeypatch.setattr(ace_tcp_client, "car_positions", lambda: bot)
    players = rp.get("/admin/rp/api/live").get_json()["players"]
    assert sum(1 for p in players if p["steam_id"] == SID) == 1   # ZCoach prioritaire s'il envoie aussi : jamais en double
    inconnu = next(p for p in players if p["name"] == "#3")
    assert inconnu["source"] == "bot" and inconnu["car"] is None and inconnu["x"] == 10.0


def test_supprimer_pilote_previent_que_le_compte_rp_reste(rp, monkeypatch):
    from app.models import Driver, DriverStatus
    from app.services.database import db
    with _ctx(rp):
        d = Driver(ingame_name="RP garde", email="rp-garde@example.com", status=DriverStatus.APPROVED, steam_id="76561190000000987")
        d.set_password("motdepasse-essai")
        db.session.add(d)
        db.session.commit()
        did = d.id
    try:
        assert "reste attaché à son Steam" in rp.get("/drivers").get_data(as_text=True)
        monkeypatch.delenv("RP_ENABLED")
        assert "reste attaché à son Steam" not in rp.get("/drivers").get_data(as_text=True)
    finally:
        with _ctx(rp):
            db.session.delete(db.session.get(Driver, did))
            db.session.commit()


def test_staff_nombres_geants_refuses_proprement(rp):
    """1e999 se lit « infini » : int() levait une erreur non rattrapée (page d'erreur au lieu du message)."""
    c = rp[0] if isinstance(rp, tuple) else rp
    for prix in ("1e999", "99999999999999999999"):
        r = c.post("/admin/rp/api/cars", data='{"key":"car_geant","label":"X","price":%s}' % prix,
                   content_type="application/json")
        assert r.status_code == 400 and r.get_json()["error"] == "price"
    r = c.post("/admin/rp/api/zones", data='{"kind":"landmark","name":"Z","x":0,"z":0,"r":25,"server_id":1e999}',
               content_type="application/json")
    assert r.status_code == 400 and r.get_json()["error"] == "server_id"
