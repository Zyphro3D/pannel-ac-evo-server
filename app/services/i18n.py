"""Traduction utilisable aussi hors requête (bot, tâches de fond, tests)."""
import os

from config import Config
from flask_babel import get_locale, gettext as _gettext


def _(msg: str, **kw) -> str:
    """Traduit si une requête est en cours ; sans contexte (tâche de fond, tests) retombe sur le français."""
    try:
        return _gettext(msg, **kw)
    except RuntimeError:
        return msg % kw if kw else msg


def current_lang() -> str | None:
    """Langue de la page en cours (« fr », « en »…), None hors requête."""
    loc = get_locale()
    return loc.language if loc else None


def panel_lang() -> str:
    """Langue par défaut du panneau. Lue dans l'environnement, où Paramètres l'écrit : Config la fige au
    démarrage, avant que les réglages enregistrés ne soient chargés."""
    lang = os.environ.get("DEFAULT_LOCALE", "").strip().lower()
    return lang if lang in Config.BABEL_SUPPORTED_LOCALES else "fr"
