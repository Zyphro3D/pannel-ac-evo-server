"""Plafond de taille des requêtes appliqué par Waitress avant de recevoir le corps.

Waitress met tout le corps en tampon sur le disque avant d'appeler Flask : le plafond de 3 Go des envois
de mods valait donc pour n'importe quel visiteur. Ici, dès les en-têtes lus, seul un admin connecté qui
vise une route de gros fichiers garde ce plafond ; les autres ont MAX_CONTENT_LENGTH.
"""
import copy
import logging

from waitress.channel import HTTPChannel
from waitress.parser import HTTPRequestParser

log = logging.getLogger(__name__)


def may_send_big_body(app, method: str, path: str, cookie: str) -> bool:
    from flask_login import current_user
    from app import _BIG_BODY_ENDPOINTS
    if method != "POST" or not cookie:
        return False
    try:
        with app.test_request_context(path, method=method, headers={"Cookie": cookie}) as ctx:
            return (ctx.request.endpoint in _BIG_BODY_ENDPOINTS
                    and current_user.is_authenticated and current_user.is_admin)
    except Exception:
        log.exception("upload_guard: contrôle impossible, gros envoi refusé")
        return False


def guarded_parser(app):
    small = app.config["MAX_CONTENT_LENGTH"]

    class GuardedParser(HTTPRequestParser):
        def parse_header(self, header_plus):
            super().parse_header(header_plus)
            if ((self.chunked or self.content_length >= small)
                    and not may_send_big_body(app, self.command, self.path, self.headers.get("COOKIE", ""))):
                self.adj = copy.copy(self.adj)      # plafond de cette requête seulement
                self.adj.max_request_body_size = small

    return GuardedParser


def install(app) -> None:
    HTTPChannel.parser_class = guarded_parser(app)
