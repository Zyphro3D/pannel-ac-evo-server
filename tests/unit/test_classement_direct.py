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
                                     track_value=TRACK, lap_time_ms=ms))
        db.session.add(LapArchive(server_id=1, steam_id="76561190000000003", nickname="Cyril", track_value=TRACK,
                                  period="2026-01", laps_json=json.dumps([{"t": 445000, "car": "voiture_test"}]),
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
    tcp._record_lap({}, 1, "76561190000000004", "Denise", "voiture_test", 430000)
    page = admin_client.get(url).get_data(as_text=True)
    assert "Denise" in page and "Alice" in page and "Bob" in page


def test_pages_publiques_sans_steamid(admin_client, laps):
    anonyme = admin_client.application.test_client()
    for url in ("/results?v=laps", "/results/laps?n=8", f"/results/circuit/{laps}"):
        r = anonyme.get(url)
        page = r.get_data(as_text=True)
        assert r.status_code == 200 and "7:19.353" in page
        assert "7656119" not in page
