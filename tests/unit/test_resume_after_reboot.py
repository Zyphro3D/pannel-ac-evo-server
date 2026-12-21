from app.services import process_manager as pm

BOOT = 1_800_000_000.0


class _Container:
    def __init__(self, status, finished):
        self.status = status
        self.attrs = {"State": {"FinishedAt": finished}}
        self.started = False

    def reload(self):
        pass

    def start(self):
        self.started = True


def _iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def _setup(monkeypatch, container, state=True):
    monkeypatch.setattr(pm, "_read_state", lambda sid: {"config": "default.json"} if state else {})
    monkeypatch.setattr(pm, "_get_aceserver_container", lambda sid: container)
    monkeypatch.setattr(pm, "_host_boot_time", lambda: BOOT)


def test_serveur_arrete_par_le_redemarrage_de_la_machine_est_relance(monkeypatch):
    c = _Container("exited", _iso(BOOT + 11))      # Docker l'a marqué sorti en redémarrant
    _setup(monkeypatch, c)
    assert pm._resume_after_host_reboot(1) and c.started


def test_plantage_apres_le_demarrage_n_est_pas_relance(monkeypatch):
    c = _Container("exited", _iso(BOOT + 3600))
    _setup(monkeypatch, c)
    assert not pm._resume_after_host_reboot(1) and not c.started


def test_arret_volontaire_n_est_pas_relance(monkeypatch):
    c = _Container("exited", _iso(BOOT + 11))
    _setup(monkeypatch, c, state=False)            # un arrêt volontaire efface le fichier d'état
    assert not pm._resume_after_host_reboot(1) and not c.started


def test_container_jamais_lance_ou_deja_en_marche(monkeypatch):
    c = _Container("created", "0001-01-01T00:00:00Z")
    _setup(monkeypatch, c)
    assert not pm._resume_after_host_reboot(1)
    c = _Container("running", _iso(BOOT + 11))
    _setup(monkeypatch, c)
    assert not pm._resume_after_host_reboot(1) and not c.started


def _launch_file(tmp_path, monkeypatch, url):
    import json
    from app.services.encoder import encode_serverconfig
    monkeypatch.setenv("ACESERVER_DIR", str(tmp_path))
    (tmp_path / "vide").mkdir(exist_ok=True)       # bibliothèque sans la config : force le repli
    monkeypatch.setenv("CONFIGS_DIR", str(tmp_path / "vide"))
    lcp = pm._launch_config_path(2)
    lcp.write_text(json.dumps({"serverconfig": encode_serverconfig({"server_name": "Trackday", "results_post_url": url}),
                               "seasondefinition": "SD", "extra_args": ["-x"]}))
    return lcp


def _read_launch(lcp):
    import json
    from app.services.encoder import decode_config
    launch = json.loads(lcp.read_text())
    return launch, decode_config(launch["serverconfig"])


def test_reprise_refait_l_url_de_resultats_du_serveur_relance(tmp_path, monkeypatch):
    # Fichier de lancement écrit avant le correctif multi-serveur : le serveur 2 y poste au nom du 1.
    lcp = _launch_file(tmp_path, monkeypatch, "http://panel:4300/api/results/ingest?server_id=1")
    c = _Container("exited", _iso(BOOT + 11))
    _setup(monkeypatch, c)
    assert pm._resume_after_host_reboot(2) and c.started
    launch, cfg = _read_launch(lcp)
    assert "server_id=2" in cfg["results_post_url"] and "server_id=1" not in cfg["results_post_url"]
    assert cfg["server_name"] == "Trackday"                                   # le reste de la config est intact
    assert launch["seasondefinition"] == "SD" and launch["extra_args"] == ["-x"]


def test_reprise_fichier_de_lancement_illisible_le_serveur_repart_quand_meme(tmp_path, monkeypatch):
    monkeypatch.setenv("ACESERVER_DIR", str(tmp_path))
    (tmp_path / "vide").mkdir(exist_ok=True)       # bibliothèque sans la config : force le repli
    monkeypatch.setenv("CONFIGS_DIR", str(tmp_path / "vide"))
    pm._launch_config_path(2).write_text("pas du json")
    c = _Container("exited", _iso(BOOT + 11))
    _setup(monkeypatch, c)
    assert pm._resume_after_host_reboot(2) and c.started


def test_url_deja_bonne_le_fichier_n_est_pas_reecrit(tmp_path, monkeypatch):
    from app.services.server_config import _results_post_url
    with pm._db_context():                     # même contexte que la reprise : avec ou sans jeton sig
        url = _results_post_url(2)
    lcp = _launch_file(tmp_path, monkeypatch, url)
    avant = lcp.read_text()
    assert not pm._refresh_launch_results_url(2) and lcp.read_text() == avant


def test_reprise_dans_l_appli_l_url_refaite_porte_le_jeton(tmp_path, monkeypatch, admin_client):
    """Sur une vraie config de lancement, dans l'appli : jeton présent, tout le reste intact."""
    import copy
    import json
    from app.services import config_builder as cb
    from app.services.encoder import decode_config
    from app.services.netutil import ingest_token
    from app.services.server_config import _default_config
    app = admin_client.app
    cfg = copy.deepcopy(_default_config())
    cfg["Server"]["ResultsPostUrl"] = "http://panel:4300/api/results/ingest?server_id=1"
    sc, sd = cb.build_launch_args(cfg)             # sans server_id : l'URL figée, comme avant la 2.6.0
    monkeypatch.setenv("ACESERVER_DIR", str(tmp_path))
    lcp = pm._launch_config_path(2)
    lcp.write_text(json.dumps({"serverconfig": sc, "seasondefinition": sd}))
    monkeypatch.setattr(pm, "_app", app)           # comme après init_watchdog(app=app)
    assert pm._refresh_launch_results_url(2)
    with app.app_context():
        attendu = ingest_token(2)
    avant, apres = decode_config(sc), _read_launch(lcp)[1]
    assert apres["results_post_url"].endswith(f"server_id=2&sig={attendu}")
    assert list(avant) == list(apres)
    assert {k: v for k, v in avant.items() if k != "results_post_url"} == \
           {k: v for k, v in apres.items() if k != "results_post_url"}
    assert _read_launch(lcp)[0]["seasondefinition"] == sd


def test_arret_du_panel_coupe_tous_les_watchdogs(monkeypatch):
    # Sinon, à l'extinction, les serveurs de jeu arrêtés en même temps que le panel passent pour plantés
    monkeypatch.setattr(pm, "_servers", {})
    stops = [pm._get_server(i)["watchdog_stop"] for i in (1, 2)]
    pm.stop_all_watchdogs()
    assert all(s.is_set() for s in stops)


# ── Réglages du panel réappliqués à la relance ──────────────────────────────────────────────

def _bibliotheque(tmp_path, monkeypatch, nom="trackday.json", **serveur):
    """Bibliothèque de configs + fichier de lancement du dernier démarrage par l'admin."""
    import copy, json
    from app.services import config_builder as cb
    from app.services.server_config import _default_config
    configs = tmp_path / "configs"
    configs.mkdir(exist_ok=True)
    cfg = copy.deepcopy(_default_config())
    cfg["Server"].update(serveur)
    (configs / nom).write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("CONFIGS_DIR", str(configs))
    monkeypatch.setenv("ACESERVER_DIR", str(tmp_path))
    sc, sd = cb.build_launch_args(cfg)
    lcp = pm._launch_config_path(2)
    lcp.write_text(json.dumps({"serverconfig": sc, "seasondefinition": sd, "extra_args": []}))
    return lcp


def _reprise(monkeypatch, config="trackday.json"):
    c = _Container("exited", _iso(BOOT + 11))
    monkeypatch.setattr(pm, "_read_state", lambda sid: {"config": config})
    monkeypatch.setattr(pm, "_get_aceserver_container", lambda sid: c)
    monkeypatch.setattr(pm, "_host_boot_time", lambda: BOOT)
    return c


def test_reprise_reapplique_le_mot_de_passe_admin_des_parametres(tmp_path, monkeypatch, admin_client):
    """Un réglage changé dans Paramètres doit valoir à la relance après coupure de la machine.
    Avant, la reprise rejouait le fichier de lancement figé au dernier démarrage par l'admin :
    un serveur pouvait garder des semaines un mot de passe ou un port périmé, sans rien signaler."""
    lcp = _bibliotheque(tmp_path, monkeypatch, AdminPassword="ancien")
    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "nouveau")      # changé dans Paramètres depuis
    monkeypatch.setattr(pm, "_app", admin_client.app)
    c = _reprise(monkeypatch)
    assert pm._resume_after_host_reboot(2) and c.started
    assert _read_launch(lcp)[1]["admin_password"] == "nouveau"


def test_reprise_reapplique_le_controle_d_acces(tmp_path, monkeypatch, admin_client):
    """Contrôle d'accès activé pendant que le serveur tournait : le fichier d'engagés doit être
    généré et cité dans les arguments de lancement à la relance."""
    lcp = _bibliotheque(tmp_path, monkeypatch)
    assert _read_launch(lcp)[1]["entry_list_path"] == ""
    monkeypatch.setattr(pm, "_app", admin_client.app)
    from app.services import access_control
    monkeypatch.setattr(access_control, "enabled", lambda server_id=None: True)
    monkeypatch.setattr(access_control, "prepare_file",
                        lambda server_id=None: f"/aceserver/entry_list_access-{server_id}.json")
    c = _reprise(monkeypatch)
    assert pm._resume_after_host_reboot(2) and c.started
    # Le fichier d'engagés est celui DE CE SERVEUR (modèle par serveur) : le serveur 2 ne repart
    # pas avec le filtre du serveur 1.
    assert _read_launch(lcp)[1]["entry_list_path"] == "/aceserver/entry_list_access-2.json"


def test_reprise_config_introuvable_le_serveur_repart_avec_l_ancien_fichier(tmp_path, monkeypatch, admin_client):
    """Config retirée de la bibliothèque : on ne sait plus reconstruire, mais le serveur repart
    (l'ancien fichier de lancement est rejoué, URL de résultats refaite comme avant)."""
    lcp = _bibliotheque(tmp_path, monkeypatch)
    avant = _read_launch(lcp)[1]["server_name"]
    monkeypatch.setattr(pm, "_app", admin_client.app)
    c = _reprise(monkeypatch, config="disparue.json")
    assert pm._resume_after_host_reboot(2) and c.started
    assert _read_launch(lcp)[1]["server_name"] == avant
