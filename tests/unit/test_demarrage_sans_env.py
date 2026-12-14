"""Aucun .env n'est nécessaire : clé de session générée et conservée, mot de passe du premier
accès généré puis déposé dans data/premier-acces.txt, et retiré dès qu'il est changé."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]


@pytest.fixture
def comptes_vierges(admin_client):
    """Base sans aucun compte admin, comme au 1er démarrage. Le super-admin du bac à sable (et la
    session connectée du client, partagée par tout le module) est rendu à la sortie."""
    from app.models import AdminAccount
    from app.services.database import db
    with admin_client.application.app_context():
        AdminAccount.query.delete()
        db.session.commit()
    yield
    with admin_client.application.app_context():
        AdminAccount.query.delete()
        sa = AdminAccount(username="superadmin", display_name="Super Admin", role="superadmin")
        sa.set_password(os.environ["SUPERADMIN_PASSWORD"])
        db.session.add(sa)
        db.session.commit()
    admin_client.post("/login", data={"username": "superadmin",
                                      "password": os.environ["SUPERADMIN_PASSWORD"]})


def test_config_demarre_sans_aucune_variable(tmp_path):
    """config.py importé sans SECRET_KEY ni mot de passe : plus de RuntimeError."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("SECRET_KEY", "ADMIN_PASSWORD", "SUPERADMIN_PASSWORD")}
    env["PYTHONPATH"] = str(RACINE)
    env["PANEL_DATA_DIR"] = str(tmp_path)   # ne rien écrire dans le data/ du dépôt
    r = subprocess.run(
        [sys.executable, "-c",
         "import config; print(len(config.Config.SECRET_KEY), repr(config.Config.ADMIN_PASSWORD))"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 0, r.stderr
    taille, mdp = r.stdout.split()
    assert int(taille) >= 32, "clé de session trop courte"
    assert mdp == "''", "aucun mot de passe ne doit être imposé par défaut"


def test_cle_de_session_conservee_entre_deux_demarrages(tmp_path, monkeypatch):
    """Une clé régénérée à chaque lancement ferait tomber toutes les sessions au redémarrage."""
    import config
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    premiere = config._generated_secret("SECRET_KEY", "secret.key")
    assert (tmp_path / "secret.key").exists()
    assert config._generated_secret("SECRET_KEY", "secret.key") == premiere


def test_variable_posee_l_emporte_sur_le_fichier(tmp_path, monkeypatch):
    import config
    monkeypatch.setenv("SECRET_KEY", "cle-imposee")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert config._generated_secret("SECRET_KEY", "secret.key") == "cle-imposee"
    assert not (tmp_path / "secret.key").exists(), "rien à écrire quand la valeur est imposée"


def test_dossier_en_lecture_seule_ne_bloque_pas_le_demarrage(tmp_path, monkeypatch):
    import config
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "interdit")
    (tmp_path / "interdit").mkdir()
    (tmp_path / "interdit").chmod(0o500)
    try:
        assert len(config._generated_secret("SECRET_KEY", "secret.key")) >= 32
    finally:
        (tmp_path / "interdit").chmod(0o700)


def test_premier_mot_de_passe_genere_et_depose(admin_client, comptes_vierges, tmp_path, monkeypatch):
    """Sans mot de passe fourni, le compte est créé quand même et le mot de passe est lisible :
    un mot de passe que personne ne voit enfermerait dehors."""
    from app import _seed_admin_accounts
    from app.models import AdminAccount
    from app.services import premier_acces
    from app.services.database import db

    monkeypatch.setattr(premier_acces, "CHEMIN", tmp_path / "premier-acces.txt")
    with admin_client.application.app_context():
        _seed_admin_accounts(db, {"SUPERADMIN_USERNAME": "superadmin",
                                  "SUPERADMIN_PASSWORD": "", "ADMIN_PASSWORD": ""})
        comptes = AdminAccount.query.all()
        assert [c.username for c in comptes] == ["superadmin"], \
            "aucun compte admin sans mot de passe fourni"
        texte = (tmp_path / "premier-acces.txt").read_text(encoding="utf-8")
        mdp = [l.split(": ", 1)[1].strip() for l in texte.splitlines() if "mot de passe" in l][0]
        assert len(mdp) >= 12
        assert comptes[0].check_password(mdp), "le mot de passe déposé doit être celui du compte"
        assert (tmp_path / "premier-acces.txt").stat().st_mode & 0o077 == 0, \
            "le fichier ne doit être lisible que par son propriétaire"


def test_fichier_retire_quand_le_mot_de_passe_change(tmp_path, monkeypatch):
    from app.services import premier_acces
    monkeypatch.setattr(premier_acces, "CHEMIN", tmp_path / "premier-acces.txt")
    premier_acces.ecrire("superadmin", "mdp-genere")
    premier_acces.oublier("quelqu-un-d-autre")
    assert (tmp_path / "premier-acces.txt").exists(), "le compte d'un autre ne doit rien retirer"
    premier_acces.oublier("superadmin")
    assert not (tmp_path / "premier-acces.txt").exists()


def test_mot_de_passe_fourni_respecte(admin_client, comptes_vierges, tmp_path, monkeypatch):
    from app import _seed_admin_accounts
    from app.models import AdminAccount
    from app.services import premier_acces
    from app.services.database import db

    monkeypatch.setattr(premier_acces, "CHEMIN", tmp_path / "premier-acces.txt")
    with admin_client.application.app_context():
        _seed_admin_accounts(db, {"SUPERADMIN_USERNAME": "superadmin", "SUPERADMIN_PASSWORD": "impose",
                                  "ADMIN_USERNAME": "admin", "ADMIN_PASSWORD": "impose-admin"})
        noms = sorted(c.username for c in AdminAccount.query.all())
        assert noms == ["admin", "superadmin"]
        assert not (tmp_path / "premier-acces.txt").exists(), \
            "rien à déposer quand le mot de passe est fourni"


def test_bandeau_tant_que_le_mot_de_passe_est_en_clair(admin_client, tmp_path, monkeypatch):
    from flask import url_for
    from app.services import premier_acces
    monkeypatch.setattr(premier_acces, "CHEMIN", tmp_path / "premier-acces.txt")
    with admin_client.application.test_request_context():
        url = url_for("admin.settings")
    assert b"premier-acces-banner" not in admin_client.get(url).data
    premier_acces.ecrire("superadmin", "mdp-genere")
    page = admin_client.get(url).data
    assert b"premier-acces-banner" in page
    assert b"mdp-genere" not in page, "le bandeau ne doit pas réafficher le mot de passe"


def test_compose_demarre_sans_env():
    """docker-compose.yml ne doit plus exiger de .env (env_file facultatif)."""
    texte = (RACINE / "docker-compose.yml").read_text(encoding="utf-8")
    assert "required: false" in texte
    assert "- ./.env:/panel/.env" not in texte, "le .env n'est plus monté dans le conteneur"


def test_entrypoint_demarre_sans_env():
    """Le conteneur refusait de démarrer sans /panel/.env : il n'est plus monté, donc plus là."""
    texte = (RACINE / "entrypoint.sh").read_text(encoding="utf-8")
    assert "/panel/.env introuvable" not in texte


def test_le_port_du_panel_arrive_dans_le_conteneur():
    """Le port publié vient de PANEL_PORT : sans .env, le panel écoutait 4300 pendant que Docker
    publiait le port demandé, et rien ne répondait."""
    texte = (RACINE / "docker-compose.yml").read_text(encoding="utf-8")
    assert 'PANEL_PORT: "${PANEL_PORT:-4300}"' in texte


def test_image_sans_donnees_du_panel():
    """data/ porte maintenant la clé de session : une image publiée avec ce dossier donnerait la
    même clé à tout le monde."""
    lignes = (RACINE / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "data/" in lignes


@pytest.mark.parametrize("script", ["install.sh", "install.ps1"])
def test_les_installeurs_n_ecrivent_plus_de_secret(script):
    texte = (RACINE / script).read_text(encoding="utf-8")
    for interdit in ("SECRET_KEY=$(rand", "SECRET_KEY            = Get-RandomHex",
                     "ADMIN_PASSWORD=$ADMIN_PW", "SUPERADMIN_PASSWORD   = $superPw"):
        assert interdit not in texte, f"{script} écrit encore un secret dans .env ({interdit})"
