"""Classement par circuit alimenté par les tours en direct, un temps par pilote et par voiture."""
import json

import pytest

TRACK = "Circuit Test|Boucle|Circuit Test|5000"


@pytest.fixture
def laps(admin_client):
    from app.models import LapArchive, LapRecord, TrackMeta
    from app.routes.leaderboard import invalidate_circuits_cache
    from app.services.database import db
    app = admin_client.application
    with app.app_context():
        tm = TrackMeta(track_value=TRACK, track_name="Circuit Test", layout="Boucle", is_active=True)
        db.session.add(tm)
        for sid, nick, ms in (("76561190000000001", "Alice", 440088), ("76561190000000001", "Alice", 439353),
                              ("76561190000000002", "Bob", 450000)):
            db.session.add(LapRecord(server_id=1, steam_id=sid, nickname=nick, car="voiture_test",
                                     track_value=TRACK, lap_time_ms=ms, lap_flags=2))
        # plus rapides, mais coupé (1), coupé en fin de session (5), formation (130) ou inconnu : jamais classés
        for i, flags in enumerate((1, 5, 130, None)):
            db.session.add(LapRecord(server_id=1, steam_id="76561190000000009", nickname="Tricheur", car="voiture_test",
                                     track_value=TRACK, lap_time_ms=300000 + i, lap_flags=flags))
        db.session.add(LapArchive(server_id=1, steam_id="76561190000000003", nickname="Cyril", track_value=TRACK,
                                  period="2026-01", laps_json=json.dumps([{"t": 445000, "car": "voiture_test", "f": 2},
                                                        {"t": 200000, "car": "voiture_test", "f": 1},
                                                        {"t": 200001, "car": "voiture_test"}]),
                                  best_lap_ms=445000, avg_lap_ms=445000, lap_count=1))
        db.session.commit()
        tid = tm.id
    invalidate_circuits_cache()
    yield tid
    with app.app_context():
        LapRecord.query.delete()
        LapArchive.query.delete()
        TrackMeta.query.filter_by(track_value=TRACK).delete()
        db.session.commit()
    invalidate_circuits_cache()


def test_un_temps_par_pilote_trie(admin_client, laps):
    from app.models import TrackMeta
    from app.routes.leaderboard import get_circuit_entries
    from app.services.database import db
    with admin_client.application.app_context():
        entries, _ = get_circuit_entries(db.session.get(TrackMeta, laps))
    assert [(e["driver"], e["time"]) for e in entries] == [
        ("Alice", "7:19.353"), ("Cyril", "7:25.000"), ("Bob", "7:30.000")]


def test_nouveau_tour_visible_tout_de_suite(admin_client, laps, monkeypatch):
    from app.services import ace_tcp_client as tcp
    url = f"/results/circuit/{laps}"
    assert "Denise" not in admin_client.get(url).get_data(as_text=True)      # remplit le cache
    monkeypatch.setattr(tcp, "_flask_app", admin_client.application)
    monkeypatch.setattr(tcp, "_refresh_track_cache", lambda c, s: {"track_value": TRACK, "session_type": "Practice"})
    tcp._record_lap({}, 1, "76561190000000004", "Denise", "voiture_test", 430000, flags=2)
    page = admin_client.get(url).get_data(as_text=True)
    assert "Denise" in page and "Alice" in page and "Bob" in page


def test_pages_publiques_sans_steamid(admin_client, laps):
    anonyme = admin_client.application.test_client()
    for url in ("/results?v=laps", "/results/laps?n=8", f"/results/circuit/{laps}"):
        r = anonyme.get(url)
        page = r.get_data(as_text=True)
        assert r.status_code == 200 and "7:19.353" in page
        assert "7656119" not in page and ("Tricheur" not in page or "circuit" in url)


CAR = (0x44A76EBF1CB7D671, 0x726EC6824769CC86)


def _broadcast(last, best=None):
    """BroadcastStateMessage avec une ligne de classement, encodé selon le schéma du jeu."""
    from app.services.ace_tcp_client import _field_varint, _varint

    def msg(n, b):
        return _varint(n << 3 | 2) + _varint(len(b)) + b

    def lap(v):
        return _field_varint(4, v[0]) + _field_varint(7, v[1])
    state = msg(6, lap(last)) + (msg(7, lap(best)) if best else b"")
    line = msg(1, _field_varint(1, CAR[0]) + _field_varint(2, CAR[1])) + msg(7, state)
    return msg(2, msg(1, b"type.googleapis.com/PlatformRaceLeaderboard") + msg(2, msg(2, line)))


@pytest.mark.parametrize("flags,classe", [(2, True), (1, False), (5, False)])
def test_drapeaux_lus_dans_le_direct(admin_client, laps, monkeypatch, flags, classe):
    import threading
    from app.services import ace_tcp_client as tcp, discord_notifier
    sid = 987
    c = tcp._get_client(sid)
    c["connected"] = True
    c["lap_flags"].clear()
    car = "%016x-%016x" % CAR
    c["car_id_to_sid"][car] = "76561190000000005"
    c["sid_car_raw"]["76561190000000005"] = "voiture_test"
    c["leaderboard"]["76561190000000005"] = {"name": "Miguel"}
    c["race_state"]["server_best_ms"] = None
    annonces = []
    monkeypatch.setattr(tcp, "_flask_app", admin_client.application)
    monkeypatch.setattr(tcp, "_refresh_track_cache", lambda c, s: {"track_value": TRACK, "session_type": "Practice"})
    monkeypatch.setattr(discord_notifier, "safe_notify", lambda *a, **k: annonces.append(a))
    # le classement arrive APRÈS la ligne du journal, comme en vrai
    t = threading.Timer(0.1, tcp._parse_broadcast, (_broadcast((439353, flags)), sid))
    t.start()
    tcp._process_log_line(f"[2026-12-06 20:32:21.588] [gameplay] [info] New lap carId {car}: 07:19.353", set(), sid)
    t.join()
    page = admin_client.get(f"/results/circuit/{laps}").get_data(as_text=True)
    assert ("Miguel" in page) is classe
    assert bool(annonces) is classe


def test_tour_inconnu_confirme_par_le_meilleur_officiel(admin_client, laps, monkeypatch):
    """Panel mis à jour en cours de session : le meilleur tour officiel valide le tour déjà en base."""
    from app.models import LapRecord
    from app.services import ace_tcp_client as tcp
    from app.services.database import db
    monkeypatch.setattr(tcp, "_flask_app", admin_client.application)
    with admin_client.application.app_context():
        for ms in (439353, 438000):
            db.session.add(LapRecord(server_id=988, steam_id="76561190000000006", nickname="Reprise",
                                     car="voiture_test", track_value=TRACK, lap_time_ms=ms))
        db.session.commit()
    tcp._parse_broadcast(_broadcast((438000, 1), best=(439353, 2)), 988)
    with admin_client.application.app_context():
        got = {r.lap_time_ms: r.lap_flags for r in LapRecord.query.filter_by(server_id=988)}
    assert got == {439353: 2, 438000: None}


def _journal():
    from datetime import datetime, timedelta, timezone
    jour = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%d")
    a, b = "4a7ed00d1638639d-92affba10bd93f8f", "439ada0485fde6d9-51fdc5b2497f0398"
    textes = ["[server] Season Definition", '[server]  "name": "Mon serveur",', '[server]   "track_content_data": {',
              '[server]    "name": "Circuit Test",', '[server]   "event_name": "Circuit Test",',
              "[gameplay] TimeAttackRemote Qualifying created",
              f"[server] Car [{a}] #85 for driver Grille (x) [76561190000000007]",
              f"[gameplay] 76561190000000007 connected (true) on car voiture_test, with new carId {a}",
              f"[server] Car [{b}] #2 for driver Coupeur [76561190000000008]",
              f"[gameplay] 76561190000000008 connected (true) on car voiture_test, with new carId {b}",
              f"[gameplay] New lap carId {a}: 06:51.660", f"[gameplay] New lap carId {a}: 06:50.000",
              f"[gameplay] New lap carId {a}: 06:55.000", f"[gameplay] New lap carId {b}: 06:23.490",
              "[gameplay] TimeAttackRemote Warmup created", f"[gameplay] New lap carId {b}: 06:40.000",
              "[gameplay] STARTING GRID (best): #0 - [85] Grille (x) (06:51.660)",
              "[gameplay] STARTING GRID (best): #1 - [2] Coupeur (35791:23.647)"]
    return [f"[{jour} 14:13:{i:02d}.000] {t.replace('] ', '] [info] ', 1)}" for i, t in enumerate(textes)]


def test_reprise_complete_du_journal(admin_client, laps):
    from app.models import LapRecord
    from app.services.lap_recovery import recover
    app = admin_client.application
    assert recover(app, 989, _journal())["ajoutés"] == 5
    assert recover(app, 989, _journal())["ajoutés"] == 0            # relancer ne double rien
    with app.app_context():
        got = {r.lap_time_ms: r.lap_flags for r in LapRecord.query.filter_by(server_id=989)}
    # officiel = valide ; plus rapide que l'officiel = coupé ; le reste inconnu
    assert got == {411660: 2, 410000: 1, 415000: None, 383490: 1, 400000: None}


def test_temps_non_verifies_visibles_et_validables(admin_client, laps):
    from app.models import LapRecord
    from app.routes.leaderboard import get_circuit_entries
    app, url = admin_client.application, f"/results/circuit/{laps}"
    with app.app_context():
        inconnu = LapRecord.query.filter_by(lap_flags=None).one().id
        coupe = LapRecord.query.filter_by(lap_flags=1).one().id
    anonyme = app.test_client()
    page = anonyme.get(url).get_data(as_text=True)
    assert "Temps non officiels" in page and "erreur vient de nous" in page
    assert "5:00.003" in page and "5:00.000" not in page and "/validate" not in page and "7656119" not in page
    anonyme.post(f"/results/laps/{inconnu}/validate")
    admin_client.post(f"/results/laps/{coupe}/validate")
    with app.app_context():
        assert LapRecord.query.filter_by(id=inconnu).one().lap_flags is None
        assert LapRecord.query.filter_by(id=coupe).one().lap_flags == 1
    assert admin_client.post(f"/results/laps/{inconnu}/validate").status_code == 302
    with app.app_context():
        from app.models import TrackMeta
        assert get_circuit_entries(TrackMeta.query.filter_by(id=laps).one())[0][0]["time"] == "5:00.003"


def test_secteurs_du_journal():
    from datetime import datetime, timedelta
    from app.services.lap_recovery import _sectors
    fin = datetime(2026, 12, 6, 20, 32, 21)

    def ev(avant_s, fin_tour, idx, ms):
        return fin - timedelta(seconds=avant_s), fin_tour, idx, ms
    # deux voitures entremêlées : somme et heures de passage désignent les bons secteurs (vrai tour de 7:19.353)
    melange = [ev(318, False, 0, 121434), ev(317, False, 0, 120000), ev(170, False, 1, 147801),
               ev(169, False, 1, 150000), ev(0, True, 2, 170118)]
    assert _sectors(melange, 439353) == (121434, 147801, 170118)
    assert _sectors(melange, 445000) == (None, None, None)
    assert _sectors([ev(65, False, 0, 60000), ev(0, True, 1, 65000)], 125000) == (60000, 65000, None)
    assert _sectors([ev(300, False, 0, 60000), ev(0, True, 1, 65000)], 125000) == (None, None, None)


def test_secteurs_du_direct():
    from app.services.ace_tcp_client import _field_varint, _read_lap_splits, _varint
    groupe = b"".join(_varint(v) for v in (121434, 147801, 170118))
    raw = _varint(3 << 3 | 2) + _varint(len(groupe)) + groupe + _field_varint(4, 439353)
    assert _read_lap_splits(raw) == (121434, 147801, 170118)
    assert _read_lap_splits(raw[:-1] + b"\x01") is None


def test_validite_reprise_des_resultats(admin_client, laps, monkeypatch):
    from datetime import timedelta
    from app.models import LapRecord, SessionResult, _utcnow
    from app.services import lap_recovery, results_parser
    from app.services.database import db
    with admin_client.application.app_context():
        for ms in (500001, 500002, 500003):
            db.session.add(LapRecord(server_id=991, steam_id="76561190000000010", nickname="R", car="voiture_test",
                                     track_value=TRACK, lap_time_ms=ms, recorded_at=_utcnow() - timedelta(hours=1)))
        db.session.add(SessionResult(raw_json="{}", raw_json_hash="reprise-test", track="x", session_type="Practice"))
        db.session.commit()
        monkeypatch.setattr(results_parser, "get_parsed", lambda r: {"standings": [
            {"player_id": "76561190000000010", "all_laps": [{"time_ms": 500001, "flags": 2}, {"time_ms": 500002, "flags": 1}]}]}
            if r.raw_json_hash == "reprise-test" else {})
        assert lap_recovery.match_session_results() == 2
        got = {r.lap_time_ms: r.lap_flags for r in LapRecord.query.filter_by(server_id=991)}
        SessionResult.query.filter_by(raw_json_hash="reprise-test").delete()
        db.session.commit()
    assert got == {500001: 2, 500002: 1, 500003: None}
