"""Options de lancement (« Extra parameters » du lanceur) : seules les options du catalogue du serveur
passent, avec une valeur du bon type ; elles arrivent sur la ligne de commande du serveur."""
import copy
import json

from app.services import launch_options as lo
from app.services.server_config import _default_config


def test_catalogue_tire_du_serveur():
    cat = lo.catalog()
    noms = [o["name"] for o in cat["options"]]
    assert len(noms) == len(set(noms)) > 150
    assert "virtual_ai_cars" in noms and "traffic_max_total_cars" in noms
    # gérées par le panel ou dangereuses : jamais proposées
    for exclu in ("serverconfig", "seasondefinition", "no_lobby", "log_debug", "url", "backend", "flagfile"):
        assert exclu not in noms
    for o in cat["options"]:
        assert o["group"] in cat["groups"]
        if o["ui"] == "slider":
            assert o["min"] < o["max"] and o["step"] > 0


def test_options_valides_gardees_le_reste_ecarte():
    texte = ("-virtual_ai_cars=8 -ai_stay_in_pits -traffic_rage=false -track_limit_safezone=0.5 "
             "-inconnue=1 -serverconfig=AAAA -no_lobby --log_debug=all -virtual_ai_cars=99 "
             "-log_info=server,network -log_warning=a;rm -traffic_max_total_cars=abc")
    assert lo.parse(texte) == {"virtual_ai_cars": "8", "ai_stay_in_pits": "true", "traffic_rage": "false",
                               "track_limit_safezone": "0.5", "log_info": "server,network"}


def test_valeur_hors_plage_du_curseur_refusee_et_doublon_le_dernier_gagne():
    assert lo.parse("-virtual_ai_cars=33") == {}
    assert lo.parse("-virtual_ai_cars=4 -virtual_ai_cars=6") == {"virtual_ai_cars": "6"}


def test_options_oui_non_ecrites_seulement_hors_defaut():
    # traffic_rage vaut oui par défaut, ai_stay_in_pits non (ancien exemple : never_ending_sessions,
    # devenue un doublon de la durée des séances, donc refusée)
    assert lo.normalize("-traffic_rage -ai_stay_in_pits=false") == ""
    assert lo.normalize("-traffic_rage=false -ai_stay_in_pits=1") == "-traffic_rage=false -ai_stay_in_pits"


def test_flags_depuis_la_config():
    cfg = copy.deepcopy(_default_config())
    assert lo.flags(cfg) == []
    cfg["Server"]["ExtraParameters"] = "-virtual_ai_cars=8 -url=evo://x -full_log_flush"
    assert lo.flags(cfg) == ["-virtual_ai_cars=8", "-full_log_flush"]
    assert lo.flags({"Server": "pas un dict"}) == [] and lo.flags(None) == []


def test_options_ecrites_au_lancement(monkeypatch, tmp_path):
    from app.services import process_manager as pm
    configs = tmp_path / "configs"
    configs.mkdir()
    cfg = copy.deepcopy(_default_config())
    cfg["Server"]["ExtraParameters"] = "-virtual_ai_cars=4 -serverconfig=pirate"
    (configs / "essai.json").write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("CONFIGS_DIR", str(configs))
    monkeypatch.setenv("ACESERVER_DIR", str(tmp_path))
    monkeypatch.setattr(pm, "_server_flags", lambda sid: [])
    monkeypatch.setattr(pm, "_extra_server_flags", lambda: [])
    lcp = pm._write_launch_config(1, "SC", "SD", "essai.json")
    assert json.loads(lcp.read_text())["extra_args"] == ["-virtual_ai_cars=4"]
    # config absente ou nom piégé : lancement sans options plutôt que pas de lancement
    assert json.loads(pm._write_launch_config(1, "SC", "SD", "../../etc/passwd").read_text())["extra_args"] == []
    assert json.loads(pm._write_launch_config(1, "SC", "SD").read_text())["extra_args"] == []


def test_enregistrement_normalise_et_reserve_au_superadmin(monkeypatch):
    from app.services import server_config as sc
    saved = {}
    monkeypatch.setattr(sc, "load_config", lambda: copy.deepcopy(_default_config()))
    monkeypatch.setattr(sc, "save_config", lambda c: saved.update(c))
    sc.apply_server_patch({"ExtraParameters": "-virtual_ai_cars=8 -serverconfig=x"}, is_superadmin=True)
    assert saved["Server"]["ExtraParameters"] == "-virtual_ai_cars=8"
    saved.clear()
    sc.apply_server_patch({"ExtraParameters": "-virtual_ai_cars=8"}, is_superadmin=False)
    assert saved["Server"].get("ExtraParameters", "") == ""


def test_fenetre_affichee_avec_toutes_les_options(admin_client):
    admin_client.get("/server")           # 1re visite : renvoi unique vers l'installation du serveur de jeu
    html = admin_client.get("/server?view=config_edit").get_data(as_text=True)
    assert 'id="modal-launch-opts"' in html and 'name="ExtraParameters"' in html
    assert html.count('class="lo-row"') == len(lo.catalog()["options"])
    assert 'data-on="click:openLaunchOpts"' in html
    # les clics des boutons de la fenêtre doivent remonter jusqu'à l'écouteur data-on de document
    fenetre = html[html.index('id="modal-launch-opts"'):]
    fenetre = fenetre[:fenetre.index('{% endif %}') if '{% endif %}' in fenetre else len(fenetre)]
    assert "@click.stop" not in fenetre[:fenetre.index('data-on="click:applyLaunchOpts"')]
