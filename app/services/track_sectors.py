"""Secteurs des circuits pour le plan du direct (style « D4 » : bords gris, trait coloré par secteur, ligne d'arrivée en damier).

Données : app/calibration/track_sectors.json, {slug: {n, start, splits, rev}} = indices des points du chemin de
static/img/tracks/<slug>.svg. Elles viennent des fichiers du jeu (lignes de chronométrage timelines*.scene, placées par la
trajectoire idéale de l'IA) et sont préparées hors du panneau, une fois par version du jeu :
- n : nombre de points du chemin (un plan redessiné le change : le test test_track_sectors le signale, refaire les données) ;
- start : point de la ligne d'arrivée ; splits : fins des secteurs, dans l'ordre de course ;
- rev : True si le chemin du SVG tourne à l'envers du sens de course.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "calibration" / "track_sectors.json"


@lru_cache(maxsize=1)
def _all() -> dict:
    try:
        raw = json.loads(_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, dict) and isinstance(v.get("n"), int)}


def get(slug: str | None) -> dict | None:
    """Secteurs du plan ``slug`` ou None (plan sans données : le direct le dessine d'une seule couleur)."""
    return _all().get(slug) if slug else None
