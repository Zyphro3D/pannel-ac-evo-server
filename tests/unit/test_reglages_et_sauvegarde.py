"""Un settings.json abîmé n'est jamais écrasé, et une sauvegarde créée peut toujours être restaurée."""
import json
import zipfile
from pathlib import Path

import pytest

from app.services import backup, lap_archiver, settings_store

ABIME = '{"PANEL_TITLE": "Mon panel", "DISCORD_INVITE_URL": "x",}'


@pytest.fixture
def reglages(admin_client):
    """Chemin de settings.json ; contenu et copies remis en état après le test."""
    import app as app_pkg
    p = Path(app_pkg._SETTINGS_PATH)
    avant = p.read_bytes() if p.exists() else None
    yield p
    for copie in p.parent.glob("settings.illisible-*.json"):
        copie.unlink()
    if avant is None:
        p.unlink(missing_ok=True)
    else:
        p.write_bytes(avant)


def _ecritures(client):
    """Toutes les façons dont le panel écrit ses réglages."""
    yield client.post("/settings", data={"_tab": "panel", "PANEL_TITLE": "Autre"})
    yield client.post("/settings/dismiss-env-notice")
    yield client.post("/settings/dismiss-env-drift")
    yield client.post("/admin/backup/settings", data={"BACKUP_KEEP": "9"})
    yield client.post("/access/settings", data={"ACCESS_CONTROL_ENABLED": "false"})
    lap_archiver._set_last_run_date("2026-12-13")


def test_reglages_illisibles_jamais_ecrases(admin_client, reglages, monkeypatch):
    import os
    monkeypatch.setenv("BACKUP_KEEP", "7")
    reglages.write_text(ABIME, encoding="utf-8")
    for r in _ecritures(admin_client):
        assert r.status_code == 302, r.request.path
        assert reglages.read_text(encoding="utf-8") == ABIME
    assert reglages.read_text(encoding="utf-8") == ABIME
    assert os.environ["BACKUP_KEEP"] == "7"                 # ni sur le disque, ni en mémoire
    copies = list(reglages.parent.glob("settings.illisible-*.json"))
    assert len(copies) == 1 and copies[0].read_text(encoding="utf-8") == ABIME
    assert "data/settings.json" in admin_client.get("/settings").get_data(as_text=True)


def test_reglages_lisibles_toujours_enregistres(admin_client, reglages):
    reglages.write_text('﻿{"PANEL_TITLE": "Mon panel"}', encoding="utf-8")   # marque du Bloc-notes
    for r in _ecritures(admin_client):
        assert r.status_code < 400
    d = json.loads(reglages.read_text(encoding="utf-8"))
    assert d["BACKUP_KEEP"] == "9" and d["PANEL_TITLE"] == "Autre" and d["__lap_archive_last_run"] == "2026-12-13"
    assert "__last_seen_version" in d and "__dismissed_env_drift" in d


@pytest.mark.parametrize("contenu", ["", "[1, 2]", ABIME, "\x00\x00"])
def test_demarrage_sur_un_fichier_abime(admin_client, reglages, contenu):
    import app as app_pkg
    reglages.write_text(contenu, encoding="utf-8")
    app_pkg._load_settings(admin_client.app)                # ne lève pas
    with pytest.raises(settings_store.SettingsUnreadable):
        settings_store.update({"A": "b"})
    assert reglages.read_text(encoding="utf-8") == contenu


def test_grosse_base_restaurable(admin_client, monkeypatch, tmp_path):
    """Base plus grosse que la limite des autres fichiers (200 Mo en vrai, réduite ici)."""
    vrais = backup._paths
    monkeypatch.setattr(backup, "_paths", lambda: {**vrais(), "media": tmp_path})
    monkeypatch.setattr(backup, "MAX_MEMBER_BYTES", 50_000)
    with admin_client.app.app_context():
        f = backup.create_backup()
        try:
            assert zipfile.ZipFile(f).getinfo("db/ace_evo.db").file_size > 50_000
            assert backup.validate(f)["format"] == 1
        finally:
            f.unlink()


def test_sauvegarde_non_restaurable_refusee_a_la_creation(admin_client, monkeypatch):
    monkeypatch.setattr(backup, "MAX_DB_BYTES", 1000)
    with admin_client.app.app_context():
        avant = set(backup.backups_dir().iterdir())
        with pytest.raises(backup.BackupError):
            backup.create_backup()
        assert set(backup.backups_dir().iterdir()) == avant   # ni zip ni reste de fichier
        # Celle prise avant une restauration reste gardée : l'état à remplacer est peut-être abîmé.
        f = backup.create_backup("avant-restauration")
        assert f.exists()
        f.unlink()


def test_sauvegarde_avec_reglages_illisibles(admin_client, reglages):
    reglages.write_text(ABIME, encoding="utf-8")
    with admin_client.app.app_context():
        f = backup.create_backup()
        try:
            assert "settings.json" not in zipfile.ZipFile(f).namelist()
            assert backup.validate(f)["includes_settings"] is False
        finally:
            f.unlink()


def test_limite_d_envoi_couvre_celle_de_la_restauration():
    import app as app_pkg
    limites = next(v for v in vars(app_pkg).values()
                   if isinstance(v, dict) and "tools.backup_restore_upload" in v)
    assert limites["tools.backup_restore_upload"] >= backup.MAX_DB_BYTES + backup.MAX_TOTAL_BYTES


@pytest.mark.parametrize("limite, valeur", [("MAX_ENTRIES", 8), ("MAX_TOTAL_BYTES", 40_000)])
def test_trop_d_images_la_base_est_sauvegardee_quand_meme(admin_client, monkeypatch, tmp_path, limite, valeur):
    """Trop d'images : la sauvegarde automatique était refusée en entier, base et réglages compris."""
    media, configs = tmp_path / "media", tmp_path / "configs"
    media.mkdir()
    configs.mkdir()
    for i in range(20):
        (media / f"{i:02}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(5000))
    vrais = backup._paths
    monkeypatch.setattr(backup, "_paths", lambda: {**vrais(), "media": media, "configs": configs})
    monkeypatch.setattr(backup, limite, valeur)
    with admin_client.app.app_context():
        f = backup.create_backup("auto")
        try:
            m = backup.validate(f)
            images = [n for n in m["contents"] if n.startswith("media/")]
            assert 0 < len(images) < 20 and m["media_skipped"] == 20 - len(images)
        finally:
            f.unlink()
