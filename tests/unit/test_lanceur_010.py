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
    """Ce que saveAll() envoie (radios Assist_*, curseurs, RaceSession[StartMode]) arrive dans la config."""
    from app.services import server_config as sc
    saved = {}
    monkeypatch.setattr(sc, "load_config", lambda: copy.deepcopy(_default_config()))
    monkeypatch.setattr(sc, "save_config", lambda c: saved.update(c))
    sc.apply_server_patch({"Assist_ideal_line": "RacingSetting_OFF", "Assist_manual_ignition": "RacingSetting_OFF",
                           "Assist_inconnue": "RacingSetting_ON", "Assist_automatic_blip": "<script>",
                           "StabilityControl": "30", "StabilityFree": False, "DamageRate": 250,
                           "Sessions": {"RaceSession": {"StartMode": "RollingStart_Short"}}})
    ev = saved["Event"]
    assert ev["Assists"] == {"ideal_line": "RacingSetting_OFF", "manual_ignition": "RacingSetting_OFF"}
    assert ev["StabilityControl"] == 30 and ev["DamageRate"] == 100
    assert saved["Sessions"]["RaceSession"]["StartMode"] == "RollingStart_Short"
    saved.clear()
    sc.apply_server_patch({"StabilityControl": 40, "StabilityFree": True,
                           "Sessions": {"RaceSession": {"StartMode": "RollingStart_Green"}}})
    assert saved["Event"]["StabilityControl"] is None
    assert "StartMode" not in saved["Sessions"]["RaceSession"]


def test_ecran_evenement_affiche_les_aides(admin_client):
    admin_client.get("/server")           # 1re visite : renvoi unique vers l'installation du serveur de jeu
    html = admin_client.get("/server?view=config_edit").get_data(as_text=True)
    assert html.count('name="Assist_') == 30
    assert 'name="RaceSession[StartMode]"' in html
    assert 'data-on="change:toggleStabilityFree:checked"' in html
