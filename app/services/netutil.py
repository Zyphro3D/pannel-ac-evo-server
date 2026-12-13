"""Adresse réelle du visiteur derrière un reverse proxy.

Waitress ignore (et supprime) X-Forwarded-For tant qu'aucun proxy n'est déclaré de confiance :
derrière Caddy / Cloudflare, ``request.remote_addr`` est donc l'adresse du proxy, la même pour tout
le monde. Conséquence : limite de débit et anti-brute-force du login partagés par tous les visiteurs.

TRUSTED_PROXIES (adresses ou réseaux CIDR, séparés par des virgules) liste les proxys qui ont le droit
de dire qui est le visiteur : pour eux seulement, l'en-tête CF-Connecting-IP est lu. Vide (défaut) =
comportement historique.
"""
import hashlib
import hmac
import ipaddress
import os
from urllib.parse import urlsplit

from flask import current_app, request
from werkzeug.middleware.proxy_fix import ProxyFix


def _networks() -> list:
    nets = []
    for raw in os.environ.get("TRUSTED_PROXIES", "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            nets.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            continue
    return nets


def _parse(addr: str):
    try:
        return ipaddress.ip_address((addr or "").strip())
    except ValueError:
        return None


def is_trusted_proxy(addr: str) -> bool:
    ip = _parse(addr)
    return bool(ip) and any(ip in net for net in _networks())


class TrustedProxyFix:
    """ProxyFix (X-Forwarded-For/Proto/Host) seulement pour une requête venue d'un proxy déclaré dans
    TRUSTED_PROXIES. Appliqué sans condition, il laissait tout visiteur direct choisir son adresse
    en mode gunicorn (Waitress supprime ces en-têtes, gunicorn non) : anti-brute-force du login et
    limite de débit contournés en changeant d'X-Forwarded-For à chaque essai."""

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app
        self.fixed = ProxyFix(wsgi_app, x_for=1, x_proto=1, x_host=1)

    def __call__(self, environ, start_response):
        if is_trusted_proxy(environ.get("REMOTE_ADDR", "")):
            return self.fixed(environ, start_response)
        return self.wsgi_app(environ, start_response)


def client_ip() -> str:
    """Adresse du visiteur : celle du proxy de confiance (CF-Connecting-IP) ou l'adresse directe."""
    peer = request.remote_addr or ""
    if is_trusted_proxy(peer):
        fwd = _parse(request.headers.get("CF-Connecting-IP", ""))
        if fwd:
            return str(fwd)
    return peer or "unknown"


def is_panel_host(host: str) -> bool:
    """True si ``host`` (sans port) est celui de PANEL_URL ou une adresse du réseau local, qu'un site
    public ne peut pas porter : IP privée, nom sans point, suffixe réservé au local."""
    host = host.lower().rstrip(".")
    url = str(current_app.config.get("PANEL_URL") or "").strip()
    if host and host == (urlsplit(url if "://" in url else "//" + url).hostname or ""):
        return True
    ip = _parse(host)
    if ip:
        return ip.is_private
    return bool(host) and ("." not in host or host.endswith((".lan", ".local", ".internal", ".home.arpa")))


def ingest_token(server_id: int) -> str:
    """Jeton ajouté à l'URL de retour des résultats : seule la config construite par le panel le porte,
    ce qui authentifie le serveur de jeu (qui ne sait pas signer ses requêtes), avec ou sans proxy."""
    # hors contexte de l'appli aussi (relance par un fil de fond) : même clé que app.config, voir config.py
    key = ((current_app.config.get("SECRET_KEY") if current_app else "") or os.environ.get("SECRET_KEY") or "").encode()
    return hmac.new(key, f"results-ingest:{int(server_id)}".encode(), hashlib.sha256).hexdigest()[:32]
