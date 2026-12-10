"""Page Live : en freeroam, le circuit affiché est celui imposé au lancement (Eifel), pas celui resté dans l'écran."""


def test_freeroam_affiche_eifel(monkeypatch):
    from app.services import process_manager, server_config
    monkeypatch.setattr(process_manager, "is_running", lambda sid: True)
    monkeypatch.setattr(process_manager, "_read_state", lambda sid: {"config": "freeroam.json"})
    ev = {"SelectedTrackValue": "Brands Hatch|GP|x|3900", "SelectedSessionTypeValue": "GameModeType_FREEROAM"}
    monkeypatch.setattr(server_config, "load_config_by_name", lambda n: {"Event": ev})
    assert server_config.get_running_server_info(2)["circuit"].startswith("Eifel")
    ev["SelectedSessionTypeValue"] = "GameModeType_PRACTICE"
    assert server_config.get_running_server_info(2)["circuit"].startswith("Brands Hatch")


def test_fond_eifel_sur_la_page_live(admin_client, monkeypatch, tmp_path):
    from app.rp import mappack
    from app.routes import live
    from app.services import server_config
    monkeypatch.setattr(live._live_state, "build_state_cached", lambda sid: {"leaderboard": [], "player_count": 0})
    monkeypatch.setattr(server_config, "get_running_server_info",
                        lambda sid: {"track_name": "Eifel", "track_layout": "Freeroam", "circuit": "Eifel — Freeroam"})
    anon = admin_client.application.test_client()
    monkeypatch.setattr(mappack, "image_path", lambda: None)
    assert anon.get("/api/timing").get_json()["track_image_url"] is None
    assert anon.get("/api/timing/eifel-map.jpg").status_code == 404
    img = tmp_path / "fond.jpg"
    img.write_bytes(b"\xff\xd8jpeg")
    monkeypatch.setattr(mappack, "image_path", lambda: img)
    url = anon.get("/api/timing").get_json()["track_image_url"]
    assert url.startswith("/api/timing/eifel-map.jpg?v=")
    r = anon.get(url)
    assert r.status_code == 200 and r.data == b"\xff\xd8jpeg"
