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


# Bloc Event d'une config enregistrée par le vrai lanceur 0.10 (essai du 10/12 : 1er-fichier.json)
EVENT_LANCEUR = {
    "AutomaticIgnitionValue": "RacingSetting_ON", "AutomaticGearboxValue": "RacingSetting_OFF",
    "AutomaticPitLimiterValue": "RacingSetting_OFF", "AutomaticClutchValue": "RacingSetting_ON",
    "AutomaticClutchOnStartValue": "RacingSetting_ON", "StandingStartAssistValue": "RacingSetting_OFF",
    "AutomaticThrottleBlipValue": "RacingSetting_OFF", "AutomaticHeadlightsValue": "RacingSetting_FREE",
    "AutomaticWipersValue": "RacingSetting_ON", "IdealLineValue": "RacingSetting_FREE",
    "StabilityControl": 50.0, "StabilityControlBypass": False, "DamageRate": 50.0, "DamageRateBypass": True,
}


def test_depart_arrete_par_defaut_et_lance_transmis():
    assert _course()["game_config"]["race_start_mode"] == "Standing_Grid"
    lance = _course(race_extra={"SelectedStartModeValue": "RollingStart_Short"})
    assert lance["game_config"]["race_start_mode"] == "RollingStart_Short"
    assert _course(race_extra={"SelectedStartModeValue": "RollingStart_Green"})["game_config"]["race_start_mode"] == "Standing_Grid"


def test_aides_toujours_envoyees_comme_le_lanceur():
    ap = _course()["asssist_preset"]
    assert {k for _, k in cb.LAUNCHER_ASSISTS} <= set(ap)
    assert all(v == "RacingSetting_FREE" for k, v in ap.items() if k.startswith(("automatic", "manual", "ideal", "standing")))
    assert (ap["stability_control_min"], ap["stability_control_max"], ap["stability_control"], ap["damage_rate"]) == \
        (0.0, 1.0, 0.0, 0.0)


def test_config_du_lanceur_lue_telle_quelle():
    """Formule de Utils.cs appliquée au fichier du lanceur : allumage inversé, stabilité fixée, dégâts envoyés
    même si DamageRateBypass est coché (le lanceur l'ignore)."""
    ap = _course(dict(EVENT_LANCEUR))["asssist_preset"]
    assert ap == {
        "type": "AssistPresetListType_CUSTOM",
        "automatic_gearbox": "RacingSetting_OFF", "automatic_clutch": "RacingSetting_ON",
        "manual_ignition": "RacingSetting_OFF", "automatic_clutch_on_start": "RacingSetting_ON",
        "automatic_pit_limiter": "RacingSetting_OFF", "automatic_blip": "RacingSetting_OFF",
        "automatic_lights": "RacingSetting_FREE", "automatic_wipers": "RacingSetting_ON",
        "ideal_line": "RacingSetting_FREE", "standing_start_assist": "RacingSetting_OFF",
        "stability_control_min": 0.5, "stability_control_max": 0.5, "stability_control": 0.5,
        "damage_rate": -0.5,
    }
    libre = _course(dict(EVENT_LANCEUR, StabilityControlBypass=True, AutomaticGearboxValue="<x>"))["asssist_preset"]
    assert (libre["stability_control_min"], libre["stability_control_max"]) == (0.0, 1.0)
    assert libre["automatic_gearbox"] == "RacingSetting_FREE"


def test_serveur_local_ajoute_no_lobby(admin_client):
    """« Serveur local » coché dans l'onglet Serveurs → -no_lobby au lancement de ce serveur seulement."""
    from app.models import Server
    from app.services import process_manager as pm
    from app.services.database import db
    app = admin_client.application
    with app.app_context():
        sid = Server.query.order_by(Server.id).first().id
    old_app = pm._app
    pm._app = app
    try:
        r = admin_client.post(f"/servers/{sid}/local", data={"local": "1"}, headers={"HX-Request": "true"})
        assert r.status_code == 200
        assert pm._server_flags(sid) == ["-no_lobby"]
        admin_client.post(f"/servers/{sid}/local", data={})
        assert pm._server_flags(sid) == []
        assert pm._server_flags(99999) == []          # serveur inconnu : lancement normal
    finally:
        pm._app = old_app
        with app.app_context():
            db.session.get(Server, sid).local_server = False
            db.session.commit()


def test_formulaire_aides_et_depart_enregistres(monkeypatch):
    """Ce que saveAll() envoie (radios Assist_*, curseurs, RaceSession[SelectedStartModeValue]) est rangé
    sous les noms du lanceur."""
    from app.services import server_config as sc
    saved = {}
    monkeypatch.setattr(sc, "load_config", lambda: copy.deepcopy(_default_config()))
    monkeypatch.setattr(sc, "save_config", lambda c: saved.update(c))
    sc.apply_server_patch({"Assist_IdealLineValue": "RacingSetting_OFF", "Assist_AutomaticIgnitionValue": "RacingSetting_ON",
                           "Assist_inconnue": "RacingSetting_ON", "Assist_AutomaticThrottleBlipValue": "<script>",
                           "StabilityControl": "30", "StabilityControlBypass": False, "DamageRate": 250,
                           "Sessions": {"RaceSession": {"SelectedStartModeValue": "RollingStart_Short"}}})
    ev = saved["Event"]
    assert ev["IdealLineValue"] == "RacingSetting_OFF" and ev["AutomaticIgnitionValue"] == "RacingSetting_ON"
    assert "inconnue" not in ev and "AutomaticThrottleBlipValue" not in ev and "Assist_inconnue" not in ev
    assert ev["StabilityControl"] == 30.0 and ev["StabilityControlBypass"] is False and ev["DamageRate"] == 100.0
    assert saved["Sessions"]["RaceSession"]["SelectedStartModeValue"] == "RollingStart_Short"
    saved.clear()
    sc.apply_server_patch({"StabilityControl": 40, "StabilityControlBypass": True,
                           "Sessions": {"RaceSession": {"SelectedStartModeValue": "RollingStart_Green"}}})
    assert saved["Event"]["StabilityControlBypass"] is True
    assert "SelectedStartModeValue" not in saved["Sessions"]["RaceSession"]


def test_ecran_evenement_affiche_les_aides(admin_client):
    admin_client.get("/server")           # 1re visite : renvoi unique vers l'installation du serveur de jeu
    html = admin_client.get("/server?view=config_edit").get_data(as_text=True)
    assert html.count('name="Assist_') == 30
    assert 'name="Assist_AutomaticIgnitionValue"' in html
    assert 'name="RaceSession[SelectedStartModeValue]"' in html
    assert 'name="StabilityControlBypass"' in html
    assert 'data-on="change:toggleStabilityFree:checked"' in html
