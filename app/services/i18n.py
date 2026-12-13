"""Traduction utilisable aussi hors requête (bot, tâches de fond, tests)."""
from flask_babel import gettext as _gettext


def _(msg: str, **kw) -> str:
    """Traduit si une requête est en cours ; sans contexte (tâche de fond, tests) retombe sur le français."""
    try:
        return _gettext(msg, **kw)
    except RuntimeError:
        return msg % kw if kw else msg
