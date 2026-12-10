"""Secteurs des plans de circuit (app/calibration/track_sectors.json) : ils doivent coller point pour point aux SVG du panneau."""
import re
from pathlib import Path

import pytest

from app.services import track_sectors
from app.services.track_map import _SVG_MAP

SVG_DIR = Path(__file__).resolve().parents[2] / "app" / "static" / "img" / "tracks"


def _points(slug):
    d = re.search(r'<path[^>]*\sd="([^"]+)"', (SVG_DIR / f"{slug}.svg").read_text(encoding="utf-8")).group(1)
    return re.findall(r"(-?[\d.]+),(-?[\d.]+)", d)


def test_chaque_circuit_du_panneau_a_ses_secteurs():
    manquants = sorted(set(_SVG_MAP.values()) - set(track_sectors._all()))
    assert manquants == []


@pytest.mark.parametrize("slug", sorted(track_sectors._all()))
def test_secteurs_alignes_sur_le_plan(slug):
    sec = track_sectors.get(slug)
    n = len(_points(slug))
    assert sec["n"] == n, "plan redessiné : refaire track_sectors.json"
    idx = [sec["start"], *sec["splits"]]
    assert all(0 <= i < n for i in idx) and len(set(idx)) == len(idx)
    # ordre de course (celui que suit static/js/track_render.js) : départ, puis chaque fin de secteur plus loin que la précédente
    seq = list(range(n))[::-1] if sec["rev"] else list(range(n))
    k = seq.index(sec["start"])
    seq = seq[k:] + seq[:k]
    pos = [seq.index(i) for i in sec["splits"]]
    assert pos == sorted(pos)


def test_circuit_inconnu_sans_secteurs():
    assert track_sectors.get("eifel") is None
    assert track_sectors.get(None) is None


def test_plans_redessines_sans_saut():
    """Suzuka GP et Fuji raccourci : points autrefois dans le désordre (sauts de plus de 100 px), refaits depuis la trajectoire de l'IA."""
    for slug in ("suzuka__layout_gp", "fuji__layout_gp_circuit_shortcut"):
        p = [(float(x), float(y)) for x, y in _points(slug)]
        assert max(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 for a, b in zip(p, p[1:])) < 15
