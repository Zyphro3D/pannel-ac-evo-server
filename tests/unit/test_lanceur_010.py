"""Lanceur 0.10 : départ lancé et aides imposées, au format du ServerLauncher Kunos (Utils.cs 27201407)."""
import copy

from app.services import config_builder as cb
from app.services.encoder import decode_config
from app.services.server_config import _default_config

def _course(event_extra=None, race_extra=None):
    cfg = copy.deepcopy(_default_config())
    cfg["Event"]["SelectedSessionTypeValue"] = "GameModeType_RACE_WEEKEND"
    cfg["Event"].update(event_extra or {})
    cfg["Sessions"].setdefault("RaceSession", {}).update(race_extra or {})
    return decode_config(cb.build_launch_args(cfg)[1])


def test_depart_arrete_par_defaut_et_lance_transmis():
    assert _course()["game_config"]["race_start_mode"] == "Standing_Grid"
    assert _course(race_extra={"StartMode": "RollingStart_Full"})["game_config"]["race_start_mode"] == "RollingStart_Full"
    assert _course(race_extra={"StartMode": "RollingStart_Green"})["game_config"]["race_start_mode"] == "Standing_Grid"


def test_aides_absentes_si_rien_n_est_impose():
    assert "asssist_preset" not in _course()
    assert "asssist_preset" not in _course({"Assists": {"ideal_line": "RacingSetting_FREE"}, "DamageRate": 100})


def test_aides_imposees_au_format_du_lanceur():
    ap = _course({"Assists": {"ideal_line": "RacingSetting_OFF", "automatic_gearbox": "<x>"},
                  "StabilityControl": 30, "DamageRate": 50})["asssist_preset"]
    assert ap["type"] == "AssistPresetListType_CUSTOM"
    assert ap["ideal_line"] == "RacingSetting_OFF" and ap["automatic_gearbox"] == "RacingSetting_FREE"
    assert ap["stability_control"] == ap["stability_control_min"] == ap["stability_control_max"] == 0.3
    assert ap["damage_rate"] == -0.5
    libre = _course({"Assists": {"ideal_line": "RacingSetting_ON"}})["asssist_preset"]
    assert (libre["stability_control_min"], libre["stability_control_max"], libre["damage_rate"]) == (0.0, 1.0, 0.0)
