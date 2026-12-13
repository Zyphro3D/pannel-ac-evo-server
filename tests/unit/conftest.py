"""Fixtures communes aux tests unitaires (pytest). Données entièrement synthétiques."""
import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("PANEL_DISABLE_MAINTENANCE", "1")   # pas de tâches de fond pendant les tests


# config.py exige ces variables à l'import : valeurs factices, uniquement pour les tests.
_TMP = tempfile.mkdtemp(prefix="panel-tests-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)   # sinon chaque passage laisse son dossier dans /tmp
for _k, _v in (("SECRET_KEY", "test-secret-key"), ("ADMIN_PASSWORD", "test-admin"),
               ("SUPERADMIN_PASSWORD", "test-superadmin"), ("SUPERADMIN_USERNAME", "superadmin"),
               ("DATABASE_URL", "sqlite:///" + _TMP + "/test.db"), ("ACESERVER_DIR", _TMP),
               ("CONFIGS_DIR", _TMP + "/configs")):
    os.environ.setdefault(_k, _v)
os.makedirs(_TMP + "/configs", exist_ok=True)


@pytest.fixture
def cars_app(tmp_path):
    """Mini application Flask avec un cars.json de test (sans base de données)."""
    cars = {"cars": [
        {"name": "preset_m4gt3_mech_1", "display_name": "BMW M4 GT3 - Standard"},
        {"name": "preset_cup_bop_1", "display_name": "Porsche 911 GT3 Cup - BOP Carrera Cup"},
        {"name": "preset_sans_classe", "display_name": "Voiture Sans Classe"},
    ]}
    cars_path = tmp_path / "cars.json"
    cars_path.write_text(json.dumps(cars), encoding="utf-8")
    app = Flask(__name__)
    app.config["CARS_JSON_PATH"] = str(cars_path)
    app.config["MODS_DIR"] = str(tmp_path / "mods")
    return app


@pytest.fixture(scope="module")
def admin_client():
    """Application complète (base SQLite temporaire) avec un super-admin connecté."""
    import app as app_pkg
    import app.routes.admin as admin_routes
    # settings.json vit à côté du code (data/) : on le détourne vers un dossier temporaire pour que les
    # tests n'écrivent ni ne lisent jamais les vrais réglages
    tmp_settings = Path(_TMP) / "settings.json"
    app_pkg._SETTINGS_PATH = tmp_settings
    admin_routes._SETTINGS_PATH = tmp_settings
    from app import create_app, limiter
    app = create_app()
    app.config["WTF_CSRF_ENABLED"] = False
    limiter.enabled = False
    client = app.test_client()
    client.post("/login", data={"username": "superadmin", "password": os.environ["SUPERADMIN_PASSWORD"]})
    client.app = app
    return client


@pytest.fixture(autouse=True)
def _etat_des_serveurs_hors_du_depot(monkeypatch):
    """En mode natif, l'état et la sortie des serveurs s'écrivent à la racine du code : on les détourne."""
    from app.services import process_manager as pm
    vrai = pm._state_file
    monkeypatch.setattr(pm, "_state_file", lambda sid: vrai(sid) if pm._DEPLOY_MODE == "docker_split"
                        else Path(_TMP) / f".server_state_{sid}")
    monkeypatch.setattr(pm, "_log_file", lambda sid: Path(_TMP) / f".server_output_{sid}.log")


@pytest.fixture
def split(monkeypatch, tmp_path, admin_client):
    """Mode docker_split sur un faux Docker. ``split(conteneur, …)`` installe les conteneurs."""
    from app.services import process_manager as pm
    from faux_docker import Client
    monkeypatch.setattr(pm, "_DEPLOY_MODE", "docker_split")
    monkeypatch.setenv("ACESERVER_DIR", str(tmp_path))
    monkeypatch.setenv("CONFIGS_DIR", admin_client.app.config["CONFIGS_DIR"])
    monkeypatch.setattr(pm, "get_player_count", lambda sid=1: 0)
    pm._is_running_cache.clear()
    pm._player_count_cache.clear()
    saved = dict(pm._servers)
    pm._servers.clear()

    def use(*conteneurs):
        cli = Client(*conteneurs)
        monkeypatch.setattr(pm, "_get_docker_client", lambda: cli)
        return cli
    yield use
    pm._servers.clear()
    pm._servers.update(saved)


@pytest.fixture
def en_marche():
    """Note un serveur comme lancé par le panel."""
    from app.services import process_manager as pm

    def go(sid=1, cfg="default.json", run="run"):
        pm._write_launch_config(sid, "x", "y")
        pm._write_state(0, cfg, "x", "y", True, 8081, run, sid)
    return go
