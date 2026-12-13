"""Textes calculés côté serveur : ils suivent la langue du visiteur, et restent en français sans visiteur."""
import threading

from app.services import ace_tcp_client, process_manager, server_config


def _cfg():
    return {"Event": {"SelectedSessionTypeValue": "GameModeType_HOTLAP", "SelectedWeatherTypeValue":
                      "GameModeSelectionWeatherType_CLEAR", "SelectedTrackValue": "Monza|GP|1|5000", "Cars": []}}


def test_resume_de_config_traduit(admin_client, monkeypatch):
    monkeypatch.setattr(process_manager, "is_running", lambda sid=1: True)
    monkeypatch.setattr(process_manager, "_read_state", lambda sid=1: {"config": "x.json"})
    monkeypatch.setattr(server_config, "load_config_by_name", lambda n: _cfg())
    assert server_config.get_running_server_info(1)["weather"] == "Dégagé"   # bot, tâches de fond
    with admin_client.app.test_request_context(headers={"Accept-Language": "de"}):
        info = server_config.get_running_server_info(1)
    assert info["weather"] not in ("Dégagé", "—") and info["mode"] != "Tour lancé"


def test_tours_de_retard_traduits(admin_client):
    label = admin_client.app.jinja_env.filters["gap_label"]
    with admin_client.app.test_request_context(headers={"Accept-Language": "en"}):
        assert label({"gap_laps": 1, "gap": "+1 tour"}) == "+1 lap"
        assert label({"gap_laps": 3, "gap": "+3 tours"}) == "+3 laps"
        assert label({"gap_laps": 0, "gap": "+1.204"}) == "+1.204"
        assert label({}) == "—"


def test_erreur_du_bot_traduite(admin_client, monkeypatch):
    monkeypatch.setattr(ace_tcp_client, "_get_client", lambda sid=1: {"lock": threading.Lock(), "connected": False})
    with admin_client.app.test_request_context(headers={"Accept-Language": "it"}):
        assert ace_tcp_client.elevate_admin(987) == "Bot TCP non connesso"
    assert ace_tcp_client.elevate_admin(987) == "Bot TCP non connecté"
