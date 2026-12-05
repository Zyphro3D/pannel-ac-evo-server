"""RP, deuxième lot : péage, passeport Eifel, police (amende de proximité, poursuites)."""
import pytest

from app.rp import police, rules
from app.rp.engine import PlayerTrack, Zone

TOLL = Zone(10, "toll", "Nordschleife", 0, 0, 30, {"price": 25})


def test_peage_debite_une_fois_par_passage():
    tr = PlayerTrack([TOLL])
    evs = []
    for i in range(60):
        evs += tr.feed(dict(t=i * 0.25, x=-60 + i * 2, y=0, z=0, speed=30, car="a"))
    eff = rules.PlayerRules().on_events(evs, {10: TOLL}, "a", {"a"}, False, 0)
    assert [(e["kind"], e["amount"], e["reason"]) for e in eff] == [("debit", 25, "toll")]


SID, COP, OTHER = "76561190000000101", "76561190000000102", "76561190000000103"


@pytest.fixture
def rp2(admin_client, monkeypatch):
    import types
    from app.rp import live
    clock = types.SimpleNamespace(t=2e6)
    monkeypatch.setattr(live, "time", types.SimpleNamespace(monotonic=lambda: clock.t))
    monkeypatch.setattr(police, "time", types.SimpleNamespace(monotonic=lambda: clock.t))
    live._sessions.clear()   # l'horloge simulée repart à chaque test : pas de session d'un test précédent
    police._chases.clear()
    monkeypatch.setenv("RP_ENABLED", "1")
    monkeypatch.setenv("RP_REQUIRE_CONNECTED", "false")
    from app.rp.models import CONSENT_VERSION, RpDevice, RpPlayer, token_hash
    from app.services.database import db
    with admin_client.app.app_context():
        for sid, name in ((SID, "Suspect"), (COP, "Agent"), (OTHER, "Passant")):
            if db.session.get(RpPlayer, sid) is None:
                db.session.add(RpPlayer(steam_id=sid, name=name, consent_version=CONSENT_VERSION))
                db.session.add(RpDevice(steam_id=sid, token_hash=token_hash("tok-" + sid)))
        db.session.commit()
    admin_client.clock = clock
    return admin_client


def _at(c, sid, x, speed=0.0, n=4):
    """le joueur envoie n échantillons à la position x (temps qui avance de 1 s par échantillon)."""
    batch = []
    for _ in range(n):
        c.clock.t += 1
        batch.append(dict(t=c.clock.t, x=x, z=0, speed=speed, car="a"))
    return c.post("/api/rp/v1/telemetry", json={"samples": batch}, headers={"Authorization": "Bearer tok-" + sid})


def test_passeport(rp2):
    c = rp2
    from app.rp import live
    ids = [c.post("/admin/rp/api/zones", json={"kind": "landmark", "name": n, "x": x, "z": 5000, "r": 30}).get_json()["id"]
           for n, x in (("Château test", 100000), ("Lac test", 102000))]
    live.invalidate_zones()
    from app.rp.models import RpZone
    from app.services.database import db
    with c.app.app_context():  # seuls nos deux lieux comptent pour ce test
        for z in RpZone.query.filter_by(kind="landmark").all():
            z.enabled = z.id in ids
        db.session.commit()
    msgs = []
    for x in (100000, 100000, 102000, 102000, 100000):
        batch = []
        for _ in range(5):
            c.clock.t += 1
            batch.append(dict(t=c.clock.t, x=x, z=5000, speed=0, car="a"))
        if x == 102000 and not any("Lac" in m for m in msgs):
            c.clock.t += 60  # trajet entre les deux lieux (pas de saut)
        msgs += [m["text"] for m in c.post("/api/rp/v1/telemetry", json={"samples": batch},
                                            headers={"Authorization": "Bearer tok-" + OTHER}).get_json()["messages"]]
    assert sum("Tampon" in m for m in msgs) == 2 and any("Passeport complet" in m for m in msgs)


def test_police_amende_de_proximite_et_poursuite(rp2):
    c = rp2
    c.post(f"/admin/rp/api/players/{COP}/role", json={"role": "police"})
    assert c.post(f"/admin/rp/api/players/{COP}/role", json={"role": "maire"}).status_code == 400
    _at(c, COP, 0)
    _at(c, SID, 500)
    with c.app.app_context():
        assert police.give_fine(COP, SID, 100, "excès") == "far"            # 500 m : pas côte à côte
        assert police.give_fine(SID, COP, 100, "vengeance") == "not_police"
        _at(c, SID, 20)
        assert police.give_fine(COP, SID, 5000, "trop") == "amount"
        assert police.give_fine(COP, SID, 100, "feu rouge") == "ok"
        assert police.start_chase(COP, SID) == "ok"
        assert police.start_chase(COP, SID) == "busy"
        from app.services.database import db
        db.session.commit()  # comme les routes : les fonctions de police n'enregistrent pas d'elles-mêmes
    for _ in range(5):  # le suspect s'arrête à 10 m du policier ; envois toutes les 2 s, comme les vrais agents
        _at(c, SID, 10, speed=0, n=2)
        _at(c, COP, 0, n=1)
    from app.rp.models import RpFine
    with c.app.app_context():
        reasons = [(f.reason, f.amount, f.issuer) for f in RpFine.query.filter_by(steam_id=SID).all()]
    assert ("police", 100, "Agent") in reasons and ("police", 500, "Agent") in reasons
    assert police.chase_of(SID) is None


def test_poursuite_semee(rp2):
    c = rp2
    c.post(f"/admin/rp/api/players/{COP}/role", json={"role": "police"})
    _at(c, COP, 0)
    _at(c, OTHER, 100)
    with c.app.app_context():
        assert police.start_chase(COP, OTHER) == "ok"
    for _ in range(4):  # le passant file à 2 km et y reste plus d'une minute
        _at(c, OTHER, 2000, speed=100, n=20)
        _at(c, COP, 0, n=1)
    assert police.chase_of(OTHER) is None


def test_saut_pendant_une_poursuite_delit_de_fuite(rp2):
    """décision du 05/12 : le suspect qui se téléporte (retour au stand) paie le délit de fuite ; le policier qui saute abandonne."""
    from app.rp.models import RpFine, RpPlayer
    from app.services.database import db
    c = rp2
    c.post(f"/admin/rp/api/players/{COP}/role", json={"role": "police"})
    _at(c, COP, 0)
    _at(c, OTHER, 100, speed=60)
    with c.app.app_context():
        pts = db.session.get(RpPlayer, OTHER).points
        assert police.start_chase(COP, OTHER) == "ok"
    _at(c, OTHER, 9000, speed=60, n=1)          # 8,9 km en 1 s : saut
    assert police.chase_of(OTHER) is None
    with c.app.app_context():
        f = RpFine.query.filter_by(steam_id=OTHER, detail="délit de fuite").order_by(RpFine.id.desc()).first()
        assert f is not None and (f.amount, f.points, f.issuer) == (1000, 3, "Agent")
        assert db.session.get(RpPlayer, OTHER).points == pts - 3
        n = RpFine.query.filter_by(steam_id=OTHER, detail="délit de fuite").count()
    _at(c, OTHER, 9000, n=2)
    _at(c, COP, 8990)                            # le policier le rejoint (saut du policier : rien pour le suspect)
    with c.app.app_context():
        assert police.start_chase(COP, OTHER) == "ok"
    _at(c, COP, 0, n=1)
    assert police.chase_of(OTHER) is None
    with c.app.app_context():
        assert RpFine.query.filter_by(steam_id=OTHER, detail="délit de fuite").count() == n
