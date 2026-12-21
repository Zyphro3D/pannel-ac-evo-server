"""Lecture et écriture de data/settings.json, le fichier des réglages du panel.

Un fichier illisible (mal corrigé à la main, coupé) n'est jamais écrasé : repartir d'un fichier vide
effaçait tous les réglages à la première écriture venue. On en garde une copie et on refuse d'écrire."""
import json
import logging
import shutil
import threading
from pathlib import Path

from app.services.i18n import _

log = logging.getLogger(__name__)
_lock = threading.Lock()


class SettingsUnreadable(Exception):
    """Le fichier existe mais ne se lit pas. Le message s'affiche tel quel à l'administrateur."""


def _path() -> Path:
    import app as app_pkg
    return Path(app_pkg._SETTINGS_PATH)


def _keep_copy(p: Path) -> None:
    """Copie à côté du fichier abîmé, une par version : elle survit à une restauration."""
    try:
        copy = p.with_name(f"settings.illisible-{int(p.stat().st_mtime)}.json")
        if not copy.exists():
            shutil.copy2(p, copy)
            log.error("settings.json illisible : copie gardée dans %s", copy.name)
    except OSError as e:
        log.warning("settings.json illisible, copie impossible : %s", e)


def read() -> dict:
    """Les réglages enregistrés, {} si le fichier n'existe pas encore ; SettingsUnreadable s'il est abîmé."""
    p = _path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))   # le Bloc-notes de Windows ajoute une marque en tête
        if not isinstance(data, dict):
            raise ValueError("ce n'est pas une liste de réglages")
        return data
    except (OSError, ValueError) as e:
        log.warning("settings.json illisible : %s", e)
        _keep_copy(p)
        raise SettingsUnreadable(_("Le fichier des réglages (data/settings.json) est illisible. Rien n'y est "
                                   "écrit tant qu'il n'est pas corrigé, ou remplacé en restaurant une "
                                   "sauvegarde.")) from e


def get(key: str, default=None):
    """Une valeur enregistrée, ``default`` si elle manque ou si le fichier est illisible."""
    try:
        return read().get(key, default)
    except SettingsUnreadable:
        return default


def drop_empty(prefix: str) -> int:
    """Retire les clés vides commençant par ``prefix`` (restes d'anciennes versions) ; retourne leur nombre.
    Une valeur renseignée reste : ce peut être un texte écrit par quelqu'un."""
    from app.services.process_manager import _atomic_write
    with _lock:
        data = read()
        old = [k for k, v in data.items() if k.startswith(prefix) and not str(v).strip()]
        if old:
            _atomic_write(_path(), json.dumps({k: v for k, v in data.items() if k not in old},
                                              indent=2, ensure_ascii=False))
        return len(old)


def update(values: dict) -> None:
    """Ajoute ou remplace des réglages, écriture atomique. SettingsUnreadable si le fichier est abîmé."""
    from app.services.process_manager import _atomic_write
    with _lock:
        data = read()
        data.update(values)
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(p, json.dumps(data, indent=2, ensure_ascii=False))
