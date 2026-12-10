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
