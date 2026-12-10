"""L'URL de résultats envoyée au jeu vise le serveur lancé, pas celle figée dans la config de bibliothèque."""
import copy
import os

from app.services import config_builder as cb
from app.services.encoder import decode_config
from app.services.server_config import _default_config


def _url(cfg, **kw):
    return decode_config(cb.build_launch_args(cfg, **kw)[0])["results_post_url"]


def test_config_figee_sur_le_serveur_1_lancee_sur_le_serveur_2():
    cfg = copy.deepcopy(_default_config())
    cfg["Server"]["ResultsPostUrl"] = "http://panel:4300/api/results/ingest?server_id=1"
    url = _url(cfg, server_id=2)
    assert "server_id=2" in url and "server_id=1" not in url


def test_sans_server_id_l_url_de_la_config_est_gardee():
    cfg = copy.deepcopy(_default_config())
    cfg["Server"]["ResultsPostUrl"] = "http://panel:4300/api/results/ingest?server_id=1"
    assert _url(cfg) == "http://panel:4300/api/results/ingest?server_id=1"


def _path(cfg, **kw):
    return decode_config(cb.build_launch_args(cfg, **kw)[0])["results_path"]


def test_results_path_par_serveur_sous_wine(monkeypatch, tmp_path):
    monkeypatch.setenv("ACESERVER_DIR", str(tmp_path))
    monkeypatch.setenv("DEPLOY_MODE", "docker_split")
    cfg = copy.deepcopy(_default_config())
    cfg["Server"]["ResultsPath"] = ""
    chemin = _path(cfg, server_id=2)
    # Séparateur final : sinon le serveur écrit server-2results_….json à côté du dossier.
    assert chemin == "Z:" + str(tmp_path / "results" / "server-2").replace("/", "\\") + "\\"
    assert (tmp_path / "results" / "server-2").is_dir()


def test_results_path_explicite_garde(monkeypatch, tmp_path):
    monkeypatch.setenv("ACESERVER_DIR", str(tmp_path))
    cfg = copy.deepcopy(_default_config())
    cfg["Server"]["ResultsPath"] = "D:\\resultats"
    assert _path(cfg, server_id=2) == "D:\\resultats"


def test_results_path_natif_finit_par_un_separateur(monkeypatch, tmp_path):
    monkeypatch.setenv("ACESERVER_DIR", str(tmp_path))
    monkeypatch.setenv("DEPLOY_MODE", "native")
    cfg = copy.deepcopy(_default_config())
    cfg["Server"]["ResultsPath"] = ""
    chemin = _path(cfg, server_id=3)
    assert chemin.endswith(os.sep) and chemin.rstrip(os.sep).endswith("server-3")
