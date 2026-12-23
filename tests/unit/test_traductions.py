"""Traductions : toute chaîne extraite du code existe en en/de/es/it, avec les mêmes paramètres, et le .mo est à jour."""
import html
import re
from pathlib import Path

import pytest
from babel.messages.extract import DEFAULT_KEYWORDS, extract_from_dir
from babel.messages.mofile import read_mo
from babel.messages.pofile import read_po

from app.services import settings_map

RACINE = Path(__file__).resolve().parents[2]
# _l (différé) et _gt (gettext) sont les alias du code : sans eux, leurs chaînes échappent à l'extraction
MOTS = {**DEFAULT_KEYWORDS, '_l': None, '_gt': None}
PARAM = re.compile(r'%\(\w+\)[a-z]|%[sd]')


def _chaines():
    methodes = [('**.py', 'python'), ('**.html', 'jinja2'), ('services/settings_map.json', settings_map.extraire)]
    # directory_filter : par défaut Babel saute les dossiers en « _ », donc templates/_partials
    ids = {m[2] for m in extract_from_dir(str(RACINE / 'app'), methodes, keywords=MOTS,
                                          directory_filter=lambda d: '__pycache__' not in str(d))}
    return {i if isinstance(i, str) else i[0] for i in ids} - {''}


CHAINES = _chaines()


def test_extraction_voit_les_alias():
    assert len(CHAINES) > 1000
    assert 'Qui peut entrer' in CHAINES
    assert 'Mot de passe des joueurs' in CHAINES  # vient de settings_map.json
    assert 'Pilotes approuvés' in CHAINES  # vient de templates/_partials


def test_carte_des_reglages_sans_pourcent():
    # « _( ) » de Jinja applique « % » au texte : un « % » nu ferait planter la page Paramètres
    assert not [t for t in settings_map.textes() if '%' in t]


@pytest.mark.parametrize('langue', ['en', 'de', 'es', 'it'])
def test_tout_est_traduit(langue):
    dossier = RACINE / 'translations' / langue / 'LC_MESSAGES'
    with open(dossier / 'messages.po', 'rb') as f:
        po = {(m.id if isinstance(m.id, str) else m.id[0]): m for m in read_po(f) if m.id}
    with open(dossier / 'messages.mo', 'rb') as f:
        mo = {(m.id if isinstance(m.id, str) else m.id[0]): m.string for m in read_mo(f) if m.id}
    manquantes = sorted(c for c in CHAINES if c not in po or not po[c].string or po[c].fuzzy)
    assert not manquantes, f'{len(manquantes)} chaîne(s) sans traduction {langue} : {manquantes[:5]}'
    perimees = sorted(c for c in CHAINES if mo.get(c) != po[c].string)
    assert not perimees, f'messages.mo {langue} à recompiler : {perimees[:5]}'
    for c in CHAINES:
        s = po[c].string
        if isinstance(s, str):
            assert sorted(PARAM.findall(c)) == sorted(PARAM.findall(s)), f'paramètres {langue} : {c[:80]}'


def test_page_parametres_en_allemand(admin_client):
    """Le gabarit passe bien chaque texte de la carte par « _( ) » : plus un seul en français à l'écran."""
    with open(RACINE / 'translations' / 'de' / 'LC_MESSAGES' / 'messages.po', 'rb') as f:
        de = {m.id: m.string for m in read_po(f) if isinstance(m.id, str)}
    admin_client.get('/lang/de')
    pages = ''.join(html.unescape(admin_client.get(f"/settings?tab={e['id']}").get_data(as_text=True))
                    for e in settings_map.ecrans() if e['ici'])
    for attendu in ('Dieser Server', 'Passwort der Spieler', 'Container von Server 1', 'Wird auf einer eigenen Seite eingestellt: Rennkonfiguration'):
        assert attendu in pages, attendu
    restes = [t for t in settings_map.textes() if de[t] != t
              and re.search(r'(>\s*|data-nom="|: )' + re.escape(t) + r'\s*[<"]', pages)]
    assert not restes, restes
