"""Freeroam (serveur 0.10) : clés envoyées au serveur, valeurs bornées, carte imposée."""
import copy

from app.services import config_builder as cb
from app.services.encoder import decode_config
from app.services.server_config import _default_config


def _season(freeroam=None, track="Brands Hatch|GP|GP Time Attack|3916"):
    cfg = copy.deepcopy(_default_config())
    cfg["Event"]["SelectedSessionTypeValue"] = cb.FREEROAM_TYPE
    cfg["Event"]["SelectedTrackValue"] = track
    if freeroam is not None:
        cfg["Sessions"]["FreeroamSession"] = freeroam
    return decode_config(cb.build_launch_args(cfg)[1])


def test_config_sans_session_freeroam_prend_les_defauts():
    sd = _season()
    gc = sd["game_config"]
    assert sd["game_type"] == "GameModeType_FREEROAM"
    assert gc["freeroam_traffic_mode"] == "FreeRoamTrafficMode_Standard"
    assert gc["freeroam_traffic_quantity"] == "FreeRoamTrafficQuantity_Medium"
    assert gc["freeroam_enable_traffic_collisions"] is True
    assert gc["freeroam_spawn_park"] == 0
    assert gc["freeroam_experience"] == "FreeRoamExperience_Easy"
    assert gc["freeroam_time_of_day"]["hour"] == 14
    assert not any(k.startswith(("practice_", "race_")) for k in gc)


def test_carte_eifel_imposee_quel_que_soit_le_circuit_choisi():
    ev = _season()["event"]
    assert (ev["track"], ev["layout"], ev["event_name"]) == ("Eifel", "Freeroam", "Freeroam")


def test_reglages_transmis():
    gc = _season({"TrafficMode": "FreeRoamTrafficMode_Realistic", "TrafficQuantity": "FreeRoamTrafficQuantity_High",
                  "EnableTrafficCollisions": False, "SpawnPark": 7, "Hour": 21, "TimeMultiplier": 6,
                  "Experience": "FreeRoamExperience_Realistic"})["game_config"]
    assert gc["freeroam_experience"] == "FreeRoamExperience_Realistic"
    assert gc["freeroam_traffic_mode"] == "FreeRoamTrafficMode_Realistic"
    assert gc["freeroam_traffic_quantity"] == "FreeRoamTrafficQuantity_High"
    assert gc["freeroam_enable_traffic_collisions"] is False
    assert gc["freeroam_spawn_park"] == 7
    assert gc["freeroam_time_of_day"]["hour"] == 21 and gc["freeroam_time_of_day"]["time_multiplier"] == 6


def test_valeurs_inconnues_ou_hors_bornes_ramenees():
    fr = cb.freeroam_settings({"Experience": "FreeRoamExperience_Hardcore", "TrafficMode": "X", "TrafficQuantity": "<script>", "Hour": 99,
                               "SpawnPark": -3, "TimeMultiplier": "abc", "EnableTrafficCollisions": "off"})
    assert fr["TrafficMode"] == "FreeRoamTrafficMode_Standard"
    assert fr["Experience"] == "FreeRoamExperience_Easy"
    assert fr["TrafficQuantity"] == "FreeRoamTrafficQuantity_Medium"
    assert fr["Hour"] == 23 and fr["SpawnPark"] == 0 and fr["TimeMultiplier"] == 1
    assert fr["EnableTrafficCollisions"] is False


def test_autres_modes_inchanges():
    cfg = copy.deepcopy(_default_config())
    cfg["Event"]["SelectedTrackValue"] = "Brands Hatch|GP|GP Time Attack|3916"
    sd = decode_config(cb.build_launch_args(cfg)[1])
    assert sd["event"]["track"] == "Brands Hatch"
    assert not any(k.startswith("freeroam_") for k in sd["game_config"])
