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
        assert "7656119" not in page and "Tricheur" not in page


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


def test_reprise_par_les_grilles_de_depart(admin_client, laps, monkeypatch):
    """Seul le temps officiel de la grille confirme un tour ; un autre serveur ou une autre semaine, non."""
    from datetime import datetime
    from app.models import LapRecord
    from app.services import ace_tcp_client as tcp
    from app.services.database import db
    monkeypatch.setattr(tcp, "_flask_app", admin_client.application)
    with admin_client.application.app_context():
        for srv, ms, jour in ((989, 111660, 4), (989, 143490, 4), (990, 111660, 4), (989, 110505, 1)):
            db.session.add(LapRecord(server_id=srv, steam_id="76561190000000007", nickname="Grille", car="voiture_test",
                                     track_value=TRACK, lap_time_ms=ms, recorded_at=datetime(2026, 12, jour, 14, 13)))
        db.session.commit()
    grille = "[2026-12-04 14:27:18.706] [gameplay] [info] STARTING GRID (best): #%d - [%d] %s (%s)\n"
    lignes = [grille % v for v in ((0, 85, "Andrew (x)", "01:51.660"), (2, 296, "Even", "35791:23.647"),
                                   (0, 85, "Andrew (x)", "01:51.660"), (1, 7, "Italo", "01:50.505"))]
    assert tcp._confirm_from_grid(lignes, 989) == 1
    with admin_client.application.app_context():
        ok = [(r.server_id, r.lap_time_ms) for r in LapRecord.query.filter_by(nickname="Grille", lap_flags=2)]
    assert ok == [(989, 111660)]
