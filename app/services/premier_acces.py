"""Premier accès : le mot de passe généré au 1er démarrage, écrit là où l'exploitant peut le lire.

Le panel démarre sans aucun .env (cf. config.py, _generated_secret). Quand personne n'a fourni de
mot de passe, app/__init__.py en génère un : un mot de passe que personne ne voit enfermerait
dehors, il est donc déposé dans data/premier-acces.txt (0600) et annoncé dans le journal. Le
fichier disparaît dès que ce mot de passe est changé depuis le panel.
"""
import logging
from config import DATA_DIR

CHEMIN = DATA_DIR / "premier-acces.txt"

_MODELE = (
    "Panel AC EVO - premier acces / first access\n"
    "  utilisateur / username : {user}\n"
    "  mot de passe / password : {password}\n"
    "\n"
    "Changez-le dans le panel (Parametres > Comptes) : ce fichier disparaitra.\n"
    "Change it in the panel (Settings > Accounts): this file will then be removed.\n"
)


def ecrire(user: str, password: str) -> bool:
    """Dépose le mot de passe généré. False si le dossier n'est pas accessible en écriture."""
    try:
        CHEMIN.parent.mkdir(parents=True, exist_ok=True)
        CHEMIN.write_text(_MODELE.format(user=user, password=password), encoding="utf-8")
        CHEMIN.chmod(0o600)
        return True
    except OSError:
        return False


def oublier(user: str) -> None:
    """Mot de passe changé : le fichier en clair n'a plus de raison d'exister. Ne touche à rien
    si c'est le mot de passe d'un autre compte qui vient de changer."""
    try:
        if not CHEMIN.exists():
            return
        if f": {user}\n" not in CHEMIN.read_text(encoding="utf-8"):
            return
        CHEMIN.unlink()
        logging.getLogger("panel.security").info(
            "Mot de passe de '%s' change : %s retire.", user, CHEMIN.name)
    except OSError:
        pass
