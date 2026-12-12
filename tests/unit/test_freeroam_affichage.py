"""Un serveur en freeroam s'affiche avec un mode lisible et sans longueur nulle."""
from app.services import process_manager, server_config


def _info(monkeypatch, mode):
    monkeypatch.setattr(process_manager, "is_running", lambda sid: True)
    monkeypatch.setattr(process_manager, "_read_state", lambda sid: {"config": "x.json"})
    cfg = {"Event": {"SelectedSessionTypeValue": mode, "SelectedTrackValue": "Monza|GP|e|5793"},
           "Server": {}, "Sessions": {}}
    monkeypatch.setattr(server_config, "load_config_by_name", lambda name: cfg)
    return server_config.get_running_server_info(1)


def test_freeroam_lisible(monkeypatch):
    info = _info(monkeypatch, "GameModeType_FREEROAM")
    assert info["mode"] == "Freeroam"
    assert info["track_km"] == ""


def test_circuit_garde_sa_longueur(monkeypatch):
    assert _info(monkeypatch, "GameModeType_PRACTICE")["track_km"] == "5.79 km"
