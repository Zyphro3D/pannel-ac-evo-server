"""Identifiants HTML en double : getElementById rend le premier, l'autre élément reste vide
(tableau « Concession » du RP, dont les lignes partaient dans la carte)."""
import collections
import re
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"
PAGES = ["/", "/results", "/timing", "/drivers", "/events", "/mods", "/access", "/vehicles", "/settings",
         "/settings?tab=accounts", "/server?view=status", "/server?view=config_edit", "/admin/overview",
         "/admin/health", "/admin/rp", "/rp"]


def _js_ids():
    """Identifiants créés par les scripts : el('…', { id: 'x' })."""
    found = {}
    for js in (APP / "static/js").glob("*.js"):
        if ".min." in js.name or js.name == "qrcode.js":
            continue
        for i in re.findall(r"\bid: '([\w-]+)'", js.read_text(encoding="utf-8")):
            found[i] = js.name
    return found


def test_aucun_id_cree_par_script_n_existe_deja_dans_une_page():
    html = "\n".join(t.read_text(encoding="utf-8") for t in (APP / "templates").rglob("*.html"))
    made = _js_ids()
    assert made, "plus aucun identifiant créé par script : ce test ne contrôle plus rien"
    assert [i for i in made if f'id="{i}"' in html] == []


@pytest.mark.parametrize("url", PAGES)
def test_pages_sans_id_en_double(admin_client, monkeypatch, url):
    monkeypatch.setenv("RP_ENABLED", "1")
    r = admin_client.get(url, follow_redirects=True)
    assert r.status_code == 200
    body = re.sub(r"<script\b.*?</script>", "", r.get_data(as_text=True), flags=re.S)
    ids = collections.Counter(re.findall(r'\sid="([^"]+)"', body))
    assert [i for i, n in ids.items() if n > 1] == []
