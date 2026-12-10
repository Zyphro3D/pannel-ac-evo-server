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
    assert gc["freeroam_experience"] == "FreeRoamExperience_Easy"   # toujours envoyé : le serveur ne tourne pas en Easy sans
    assert gc["freeroam_time_of_day"]["hour"] == 14
    assert not any(k.startswith(("practice_", "race_")) for k in gc)


def test_carte_eifel_imposee_quel_que_soit_le_circuit_choisi():
    ev = _season()["event"]
    assert (ev["track"], ev["layout"], ev["event_name"]) == ("Eifel", "Freeroam", "Freeroam")


SPAWNS = [{"name": n} for n in ("Touristenfahrten", "Welcherath", "Adenau", "Wirft")]


def test_reglages_du_lanceur_transmis(monkeypatch):
    """Session freeroam d'un fichier du lanceur 0.10 (essai du 10/12 : 2eme-fichier.json) → même game_config
    que la commande du lanceur (Adenau = 3e point de la liste du jeu = 2)."""
    monkeypatch.setattr(cb, "_freeroam_spawns", lambda: SPAWNS)
    gc = _season({"SelectedTrafficModeValue": "FreeRoamTrafficMode_Realistic",
                  "SelectedTrafficQuantityValue": "FreeRoamTrafficQuantity_High", "EnableTrafficCollisions": False,
                  "SelectedSpawnValue": "Adenau", "Hour": 20, "Minute": 0, "TimeMultiplier": 1})["game_config"]
    assert gc == {
        "freeroam_time_of_day": {"year": 2024, "month": 8, "day": 15, "hour": 20, "minute": 0, "second": 0,
                                 "time_multiplier": 1},
        "freeroam_traffic_mode": "FreeRoamTrafficMode_Realistic", "freeroam_traffic_quantity": "FreeRoamTrafficQuantity_High",
        "freeroam_enable_traffic_collisions": False, "freeroam_spawn_park": 2,
        "freeroam_experience": "FreeRoamExperience_Easy",   # en plus du lanceur : sans elle, pas de mode Easy
    }
    assert _season({"Experience": "FreeRoamExperience_Realistic"})["game_config"]["freeroam_experience"] == \
        "FreeRoamExperience_Realistic"


def test_point_d_apparition_par_nom():
    assert cb.freeroam_spawn_park("Adenau", SPAWNS) == 2
    assert cb.freeroam_spawn_park("Inconnu", SPAWNS) == 0 and cb.freeroam_spawn_park(None, []) == 0


def test_valeurs_inconnues_ou_hors_bornes_ramenees():
    fr = cb.freeroam_settings({"Experience": "FreeRoamExperience_Hardcore", "SelectedTrafficModeValue": "X",
                               "SelectedTrafficQuantityValue": "<script>", "Hour": 99, "SelectedSpawnValue": 3,
                               "TimeMultiplier": "abc", "EnableTrafficCollisions": "off"})
    assert fr["SelectedTrafficModeValue"] == "FreeRoamTrafficMode_Standard"
    assert fr["Experience"] == "FreeRoamExperience_Easy"
    assert fr["SelectedTrafficQuantityValue"] == "FreeRoamTrafficQuantity_Medium"
    assert fr["Hour"] == 23 and fr["SelectedSpawnValue"] is None and fr["TimeMultiplier"] == 1
    assert fr["EnableTrafficCollisions"] is False


def test_autres_modes_inchanges():
    cfg = copy.deepcopy(_default_config())
    cfg["Event"]["SelectedTrackValue"] = "Brands Hatch|GP|GP Time Attack|3916"
    sd = decode_config(cb.build_launch_args(cfg)[1])
    assert sd["event"]["track"] == "Brands Hatch"
    assert not any(k.startswith("freeroam_") for k in sd["game_config"])


def test_points_d_apparition_lus_dans_le_fichier_du_jeu(monkeypatch, tmp_path):
    import json
    from config import Config
    f = tmp_path / "events_freeroam.json"
    f.write_text(json.dumps({"events": [{"spawns": SPAWNS}]}), encoding="utf-8")
    monkeypatch.setattr(Config, "EVENTS_FREEROAM_JSON_PATH", str(f))
    assert [sp["name"] for sp in cb._freeroam_spawns()][2] == "Adenau"
    monkeypatch.setattr(Config, "EVENTS_FREEROAM_JSON_PATH", str(tmp_path / "absent.json"))
    assert cb._freeroam_spawns() == []
