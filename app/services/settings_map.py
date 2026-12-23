"""Carte des réglages : où chaque réglage se règle, et sous quel nom en clair.

Issue du relevé de la phase 2 (313 réglages recensés un par un) et de la maquette validée par
Florian le 14/12/2026. Elle sert deux choses :

1. **Un réglage, un seul endroit.** Chaque réglage a un écran et un seul ; la navigation de la page
   Paramètres est construite depuis cette carte, pas écrite à la main. Les écrans qui existent déjà
   comme pages à part (configuration de course, événement, championnat, contenu, roulement, barèmes
   du jeu de rôle) sont dans le menu avec un renvoi, sans recopier leurs champs ici.
2. **Aucun réglage oublié.** Le contrôle automatique de la maquette devient une épreuve de la suite
   de tests : tout réglage de la carte doit être atteignable.

La carte se régénère depuis le relevé avec `~/notes/evopanel-phase2/` ; elle est versionnée parce que
le panneau doit savoir ranger ses réglages sans dépendre d'un dossier de travail.
"""
import json
from functools import lru_cache
from pathlib import Path

_FICHIER = Path(__file__).resolve().parent / "settings_map.json"


@lru_cache(maxsize=1)
def _carte() -> dict:
    try:
        return json.loads(_FICHIER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ecrans": [], "reglages": [], "fusion": {}}


def ecrans() -> list[dict]:
    """Les 16 écrans, dans l'ordre du menu (espace, nom, tenu ici ou renvoi)."""
    return _carte()["ecrans"]


def ecran(ecran_id: str) -> dict | None:
    return next((e for e in ecrans() if e["id"] == ecran_id), None)


def espaces() -> list[dict]:
    """Les trois espaces du menu avec leurs écrans."""
    out: list[dict] = []
    for e in ecrans():
        if not out or out[-1]["nom"] != e["espace"]:
            out.append({"nom": e["espace"], "desc": e["espace_desc"], "ecrans": []})
        out[-1]["ecrans"].append(e)
    return out


def reglages(ecran_id: str | None = None, champs_seuls: bool = False) -> list[dict]:
    """Les réglages d'un écran (tous si ``ecran_id`` est None), les « Avancé » en dernier."""
    rows = [r for r in _carte()["reglages"] if ecran_id is None or r["ecran"] == ecran_id]
    if champs_seuls:
        rows = [r for r in rows if r["type"] == "champ"]
    return sorted(rows, key=lambda r: (r["avance"], r["nom"].lower()))


def nom(cle: str, defaut: str = "") -> str:
    """Le nom en clair d'un réglage (Florian ne veut plus voir les noms techniques)."""
    return next((r["nom"] for r in _carte()["reglages"] if r["cle"] == cle), defaut or cle)


def ecran_de(cle: str) -> str | None:
    return next((r["ecran"] for r in _carte()["reglages"] if r["cle"] == cle), None)


def fusion() -> dict:
    """Doublons fusionnés par le modèle par serveur : ancien champ → réglage conservé."""
    return _carte()["fusion"]


def textes() -> set[str]:
    """Les textes de la carte que la page Paramètres affiche, donc à traduire."""
    ici = {e["id"] for e in ecrans() if e["ici"]}
    vus = {e[c] for e in ecrans() for c in ("nom", "espace", "espace_desc", "renvoi")}
    vus |= {r["nom"] for r in _carte()["reglages"] if r["type"] == "champ" and r["ecran"] in ici}
    vus |= {r[c] for r in reglages("env") if r["lecture_seule"] for c in ("nom", "aide")}
    return {t for t in vus if t}


def extraire(fileobj, keywords, comment_tags, options):
    """Extracteur Babel (babel.cfg) : ces textes viennent du JSON, « _( ) » ne les montre pas à Babel."""
    return [(1, "_", t, []) for t in sorted(textes())]
