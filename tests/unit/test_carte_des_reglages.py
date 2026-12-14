"""Contrôle automatique de la refonte : aucun réglage oublié, aucun réglage à deux endroits.

Reprend le contrôle affiché par la maquette (phase 3) et l'installe dans la suite de tests, pour
qu'il reste vrai après coup. La carte (app/services/settings_map.json) vient du relevé de la
phase 2 : 305 réglages, 16 écrans, trois espaces.
"""
import re

import pytest

from app.services import settings_map

# Les écrans que la page Paramètres rend elle-même.
ECRANS_ICI = [e["id"] for e in settings_map.ecrans() if e["ici"]]


def test_trois_espaces_et_seize_ecrans():
    espaces = settings_map.espaces()
    assert [e["nom"] for e in espaces] == ["Le panneau", "Les serveurs", "Courses et événements"]
    assert len(settings_map.ecrans()) == 16
    for e in settings_map.ecrans():
        assert e["nom"], e["id"]
        assert e["ici"] or e["route"], f"{e['id']} n'est ni tenu ici ni renvoyé vers une page"


def test_aucun_ecran_vide():
    for e in settings_map.ecrans():
        assert settings_map.reglages(e["id"]), f"écran sans aucun réglage : {e['id']}"


def test_chaque_reglage_a_un_ecran_et_un_seul():
    vus = {}
    for r in settings_map.reglages():
        assert r["ecran"], r["cle"]
        assert r["cle"] not in vus, f"{r['cle']} rangé deux fois ({vus.get(r['cle'])} et {r['ecran']})"
        vus[r["cle"]] = r["ecran"]
    assert len(vus) == 307


def test_chaque_reglage_a_un_nom_en_clair():
    """Florian, 14/12/2026 : « noms en clair uniquement »."""
    for r in settings_map.reglages():
        assert r["nom"] and r["nom"] != r["cle"], r["cle"]
        assert not re.fullmatch(r"[A-Z0-9_]{4,}", r["nom"]), r["cle"]


@pytest.mark.parametrize("ecran_id", ECRANS_ICI)
def test_chaque_ecran_sert_sa_page(admin_client, ecran_id):
    r = admin_client.get(f"/settings?tab={ecran_id}")
    assert r.status_code == 200, ecran_id


def test_aucun_reglage_dun_ecran_tenu_ici_nest_absent_de_sa_page(admin_client):
    """Le contrôle de la maquette : chaque réglage de la carte doit être atteignable sur son écran.
    Les « blocs » (une action, une liste, un envoi de fichier) ne sont pas des champs : on vérifie
    seulement les champs, un par un, sous leur nom de formulaire."""
    from app.services import server_settings
    pages = {e: admin_client.get(f"/settings?tab={e}").get_data(as_text=True) for e in ECRANS_ICI}
    manquants = []
    for r in settings_map.reglages(champs_seuls=True):
        if r["ecran"] not in pages or r["ailleurs"]:
            continue           # réglé sur une autre page, ou sans effet : la carte dit où
        cle = r["cle"]
        page = pages[r["ecran"]]
        if r["lecture_seule"]:
            atteignable = f'data-reglage="{cle}"' in page       # affiché en lecture (fichier .env)
        else:
            nom = f"ps_{cle}" if cle in server_settings.PER_SERVER_KEYS else cle
            atteignable = f'name="{nom}"' in page
        if not atteignable:
            manquants.append(f"{cle} (écran {r['ecran']})")
    assert not manquants, "réglages sans champ sur leur écran : " + ", ".join(sorted(manquants))


def test_un_reglage_nest_jamais_proposé_sur_deux_ecrans(admin_client):
    from app.services import server_settings
    pages = {e: admin_client.get(f"/settings?tab={e}").get_data(as_text=True) for e in ECRANS_ICI}
    doublons = []
    for r in settings_map.reglages(champs_seuls=True):
        cle = r["cle"]
        nom = f"ps_{cle}" if cle in server_settings.PER_SERVER_KEYS else cle
        ou = [e for e, html in pages.items() if f'name="{nom}"' in html]
        if r["ailleurs"]:
            continue
        if len(ou) > 1:
            doublons.append(f"{cle} → {', '.join(sorted(ou))}")
    assert not doublons, "réglages proposés à plusieurs endroits : " + "; ".join(sorted(doublons))


def test_les_reglages_par_serveur_sont_sur_un_ecran_de_serveur():
    """Un mot de passe du jeu, un contrôle d'accès ou un bot ne se règle que depuis un serveur."""
    from app.services import server_settings
    ecrans_serveur = {e["id"] for e in settings_map.ecrans() if e["par_serveur"]}
    for cle in server_settings.PER_SERVER_KEYS:
        ecran = settings_map.ecran_de(cle)
        assert ecran in ecrans_serveur, f"{cle} rangé hors des écrans de serveur ({ecran})"
