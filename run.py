import logging
import os
import signal
from logging.handlers import RotatingFileHandler
from pathlib import Path

# ── Logging vers fichier rotatif (avant create_app) ──────────────────────────
_log_dir = Path(__file__).parent / "logs"
_log_dir.mkdir(exist_ok=True)
_fmt = logging.Formatter("%(asctime)s %(levelname)-8s %(name)s — %(message)s")
_file_handler = RotatingFileHandler(
    _log_dir / "app.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8"
)
_file_handler.setFormatter(_fmt)
_console_handler = logging.StreamHandler()
_console_handler.setFormatter(_fmt)
_log_level = getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)
logging.basicConfig(level=_log_level, handlers=[_file_handler, _console_handler])

_version = (Path(__file__).parent / "VERSION").read_text().strip()

from app import create_app

app = create_app()


def _on_sigterm(then):
    """Arrêt demandé (docker stop, extinction) : watchdogs coupés, puis arrêt normal du serveur web.
    Sans gestionnaire, Python en PID 1 ignore SIGTERM et Docker finit par le tuer."""
    from app.services.process_manager import stop_all_watchdogs

    def handler(signum, frame):
        stop_all_watchdogs()
        then(signum, frame)
    signal.signal(signal.SIGTERM, handler)


def _exit(signum, frame):
    raise SystemExit(0)     # Waitress l'intercepte : requêtes en cours terminées (5 s au plus)


# Importé par un worker gunicorn (HTTPS) : son propre gestionnaire est déjà en place, on le garde
if __name__ != "__main__" and callable(signal.getsignal(signal.SIGTERM)):
    _on_sigterm(signal.getsignal(signal.SIGTERM))

if __name__ == "__main__":
    import socket

    host     = "0.0.0.0"
    port     = int(os.environ.get("PANEL_PORT", 4300))
    ssl_cert = os.environ.get("SSL_CERTFILE", "").strip()
    ssl_key  = os.environ.get("SSL_KEYFILE", "").strip()

    local_ip = socket.gethostbyname(socket.gethostname())
    scheme   = "https" if ssl_cert and ssl_key else "http"

    _log = logging.getLogger("panel.startup")
    _log.info("=" * 52)
    _log.info("  AC EVO Server Panel  v%s", _version)
    _log.info("=" * 52)
    _log.info("  Local   : %s://127.0.0.1:%s", scheme, port)
    _log.info("  Réseau  : %s://%s:%s", scheme, local_ip, port)
    _log.info("  Logs    : logs/app.log")
    _log.info("=" * 52)
    _log.info("  CTRL+C pour arrêter")

    if ssl_cert and ssl_key:
        # gunicorn gère nativement les certificats SSL
        os.execvp("gunicorn", [
            "gunicorn",
            "--bind",    f"{host}:{port}",
            "--workers", "1",   # single process — global state + background threads require it
            "--threads", "8",
            "--graceful-timeout", "5",   # sous les 10 s de Docker (défaut gunicorn : 30 s)
            "--certfile", ssl_cert,
            "--keyfile",  ssl_key,
            "--access-logfile", "-",
            "run:app",
        ])
    else:
        from waitress import serve
        from app.services.upload_guard import install
        install(app)      # corps au-delà de MAX_CONTENT_LENGTH : admins connectés seulement
        _on_sigterm(_exit)
        # Le défaut Waitress (1 Go) est sous le plafond de 3 Go que la route
        # d'upload de mods vérifie elle-même (admin.py:mods_upload) — sans ça,
        # tout mod entre 1 et 3 Go se fait rejeter par Waitress avant même
        # d'atteindre ce contrôle applicatif.
        serve(app, host=host, port=port, threads=8, max_request_body_size=3_200_000_000)
