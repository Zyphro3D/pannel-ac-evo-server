"""Modèle « par serveur » (validé le 14/12/2026) : chaque serveur a ses mots de passe, son contrôle
d'accès et son bot ; la valeur globale ne sert plus que de repli, et « Propager » la recopie.

Les épreuves de comportement (un serveur n'écrase plus l'autre) sont celles qui comptent : avant
cette version, le mot de passe saisi pour le serveur 2 partait dans la config de tous les serveurs.
"""
import json
import os
from pathlib import Path

import pytest


@pytest.fixture
def deux_serveurs(admin_client):
    """Deux serveurs en base, sans aucun réglage propre au départ."""
    from app.models import Server, ServerSetting
    from app.services.database import db
    with admin_client.app.app_context():
        ServerSetting.query.delete()
        for sid, nom in ((1, "Serveur 1"), (2, "Serveur 2")):
            if db.session.get(Server, sid) is None:
                db.session.add(Server(id=sid, name=nom, slug=f"s{sid}",
                                      container_name=f"ace-server-{sid}"))
        db.session.commit()
        yield admin_client.app
        ServerSetting.query.delete()
        db.session.commit()


# ── Le magasin : valeur du serveur, sinon valeur globale ──────────────────────

def test_repli_sur_la_valeur_globale(deux_serveurs, monkeypatch):
    from app.services import server_settings as ss
    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "global")
    with deux_serveurs.app_context():
        assert ss.get(1, "SERVER_ADMIN_PASSWORD") == "global"


def test_la_valeur_du_serveur_gagne(deux_serveurs, monkeypatch):
    from app.services import server_settings as ss
    from app.services.database import db
    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "global")
    with deux_serveurs.app_context():
        ss.set_many(1, {"SERVER_ADMIN_PASSWORD": "propre-au-1"})
        db.session.commit()
        assert ss.get(1, "SERVER_ADMIN_PASSWORD") == "propre-au-1"
        assert ss.get(2, "SERVER_ADMIN_PASSWORD") == "global"


def test_vider_un_mot_de_passe_sur_un_seul_serveur(deux_serveurs, monkeypatch):
    """Une valeur vide enregistrée est un choix : « ce serveur est ouvert », malgré le global."""
    from app.services import server_settings as ss
    from app.services.database import db
    monkeypatch.setenv("SERVER_DRIVER_PASSWORD", "global")
    with deux_serveurs.app_context():
        ss.set_many(2, {"SERVER_DRIVER_PASSWORD": ""})
        db.session.commit()
        assert ss.get(2, "SERVER_DRIVER_PASSWORD") == ""
        assert ss.get(1, "SERVER_DRIVER_PASSWORD") == "global"


def test_retour_au_reglage_global(deux_serveurs, monkeypatch):
    from app.services import server_settings as ss
    from app.services.database import db
    monkeypatch.setenv("ACE_BOT_NAME", "Bot global")
    with deux_serveurs.app_context():
        ss.set_many(1, {"ACE_BOT_NAME": "Bot du 1"})
        db.session.commit()
        ss.set_many(1, {"ACE_BOT_NAME": None})
        db.session.commit()
        assert ss.get(1, "ACE_BOT_NAME") == "Bot global"


def test_cle_inconnue_refusee(deux_serveurs):
    from app.models import ServerSetting
    from app.services import server_settings as ss
    from app.services.database import db
    with deux_serveurs.app_context():
        assert ss.set_many(1, {"DATABASE_URL": "sqlite:///pirate.db"}) == 0
        db.session.commit()
        assert ServerSetting.query.filter_by(key="DATABASE_URL").count() == 0


def test_lecture_sans_serveur_connu(deux_serveurs, monkeypatch):
    """Les tâches sans serveur en vue lisent encore le global, sans lever."""
    from app.services import server_settings as ss
    monkeypatch.setenv("RATING_MIN_RACES", "7")
    with deux_serveurs.app_context():
        assert ss.get_int(None, "RATING_MIN_RACES", 5) == 7


# ── Propager ──────────────────────────────────────────────────────────────────

def test_propager_un_reglage(deux_serveurs, monkeypatch):
    from app.services import server_settings as ss
    from app.services.database import db
    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "global")
    with deux_serveurs.app_context():
        ss.set_many(1, {"SERVER_ADMIN_PASSWORD": "secret1", "ACE_BOT_NAME": "Bot du 1"})
        db.session.commit()
        assert ss.propagate(1, [2], ["SERVER_ADMIN_PASSWORD"]) == 1
        db.session.commit()
        assert ss.get(2, "SERVER_ADMIN_PASSWORD") == "secret1"
        assert ss.get(2, "ACE_BOT_NAME") != "Bot du 1"      # non demandé : pas touché


def test_propager_ne_se_copie_pas_sur_lui_meme(deux_serveurs):
    from app.services import server_settings as ss
    with deux_serveurs.app_context():
        assert ss.propagate(1, [1]) == 0


def test_propager_refuse_une_cle_inconnue(deux_serveurs):
    from app.services import server_settings as ss
    with deux_serveurs.app_context():
        assert ss.propagate(1, [2], ["DATABASE_URL"]) == 0


# ── Migration : rien ne change de visible ─────────────────────────────────────

def test_semis_depuis_les_valeurs_globales(deux_serveurs, monkeypatch):
    from app.models import ServerSetting
    from app.services import server_settings as ss
    from app.services.database import db
    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "global")
    monkeypatch.setenv("ACCESS_CONTROL_ENABLED", "true")
    with deux_serveurs.app_context():
        cree = ss.seed_from_globals(db)
        assert cree > 0
        assert ss.get(1, "SERVER_ADMIN_PASSWORD") == "global"
        assert ss.get_bool(2, "ACCESS_CONTROL_ENABLED") is True
        avant = ServerSetting.query.count()
        assert ss.seed_from_globals(db) == 0              # deux fois de suite : rien de plus
        assert ServerSetting.query.count() == avant


# ── Comportement : le défaut n° 1 du relevé ───────────────────────────────────

def test_le_mot_de_passe_dun_serveur_ne_part_plus_partout(deux_serveurs, monkeypatch):
    """Config construite pour le serveur 2 : son mot de passe, pas celui du serveur 1 ni le global."""
    from app.services import server_config, server_settings as ss
    from app.services.database import db
    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "global")
    with deux_serveurs.app_context():
        ss.set_many(1, {"SERVER_ADMIN_PASSWORD": "pw-serveur-1"})
        ss.set_many(2, {"SERVER_ADMIN_PASSWORD": "pw-serveur-2"})
        db.session.commit()
        cfg1 = server_config.inject_server_settings({"Server": {}}, server_id=1)
        cfg2 = server_config.inject_server_settings({"Server": {}}, server_id=2)
        assert cfg1["Server"]["AdminPassword"] == "pw-serveur-1"
        assert cfg2["Server"]["AdminPassword"] == "pw-serveur-2"


def test_bot_configure_par_serveur(deux_serveurs, monkeypatch):
    """Le bot tournait déjà par serveur ; sa configuration aussi, maintenant."""
    from app.services import ace_tcp_client, server_settings as ss
    from app.services.database import db
    monkeypatch.setenv("ACE_BOT_NAME", "Bot global")
    with deux_serveurs.app_context():
        ss.set_many(2, {"ACE_BOT_NAME": "Commissaire", "ACE_BOT_STEAM_ID": "76561190000000002"})
        db.session.commit()
        appels = []
        monkeypatch.setattr(ace_tcp_client, "start", lambda **kw: appels.append(kw))
        from app.models import Server
        for sid in (1, 2):
            srv = db.session.get(Server, sid)
            ace_tcp_client.start_for_server(srv, {"ACE_BOT_STEAM_ID": "76561190000000001",
                                                  "ACE_BOT_NAME": "Bot global"})
        par_serveur = {a["server_id"]: a for a in appels}
        assert par_serveur[1]["bot_name"] == "Bot global"
        assert par_serveur[2]["bot_name"] == "Commissaire"
        assert par_serveur[2]["steam_id"] == "76561190000000002"


def test_controle_dacces_par_serveur(deux_serveurs, monkeypatch):
    """Serveur 1 filtré, serveur 2 ouvert : chacun a son fichier d'engagés, ou pas de fichier."""
    from app.services import access_control, server_settings as ss
    from app.services.database import db
    monkeypatch.setenv("ACCESS_CONTROL_ENABLED", "false")
    with deux_serveurs.app_context():
        ss.set_many(1, {"ACCESS_CONTROL_ENABLED": "true"})
        db.session.commit()
        assert access_control.enabled(1) is True
        assert access_control.enabled(2) is False
        chemin = access_control.prepare_file(1)
        assert chemin and Path(chemin).name == "entry_list_access-1.json"
        assert json.loads(Path(chemin).read_text())["version"] == 1


# ── Un réglage = un seul endroit : le json, pas les options de lancement ──────

def test_une_option_qui_double_une_case_est_refusee():
    """Les options de lancement passent APRÈS -serverconfig sur la ligne de commande : elles
    écrasaient en silence la case correspondante de la config de course. Le json fait foi."""
    from app.services import launch_options
    assert launch_options.parse("-mandatory_pitstop_refuel -dynamic_weather") == {}
    assert launch_options.flags({"Server": {"ExtraParameters": "-never_ending_sessions"}}) == []
    noms = {o["name"] for o in launch_options.catalog()["options"]}
    assert "mandatory_pitstop_refuel" not in noms      # plus proposée dans « les options »
    assert "ram_limit_mb" in noms                      # une option sans case, elle, reste


def test_le_nettoyage_retire_une_option_doublon_deja_enregistree():
    from app.services import launch_options
    assert launch_options.normalize("-ram_limit_mb=2048 -dynamic_weather") == "-ram_limit_mb=2048"


def test_chaque_option_doublon_dit_ou_se_regle_le_vrai_reglage():
    from app.services import launch_options
    assert launch_options.SHADOWED
    for nom, ou in launch_options.SHADOWED.items():
        assert ou.strip(), f"{nom} : il faut dire où se règle ce paramètre"


# ── Enregistrer et propager depuis le panel ───────────────────────────────────

def test_enregistrer_un_reglage_pour_le_serveur_courant(deux_serveurs, admin_client):
    from app.services import server_settings as ss
    r = admin_client.post("/settings", data={
        "_tab": "server", "_server_form": "db",
        "ps_SERVER_ADMIN_PASSWORD": "pw-du-1",
        "ps_ACE_BOT_NAME": "Commissaire",
        "ps_ACCESS_CONTROL_ENABLED": "true",
    }, follow_redirects=False)
    assert r.status_code in (200, 302)
    with deux_serveurs.app_context():
        sid = 1
        assert ss.get(sid, "SERVER_ADMIN_PASSWORD") == "pw-du-1"
        assert ss.get(sid, "ACE_BOT_NAME") == "Commissaire"
        assert ss.get_bool(sid, "ACCESS_CONTROL_ENABLED") is True


def test_propager_depuis_le_panel(deux_serveurs, admin_client):
    from app.services import server_settings as ss
    from app.services.database import db
    with deux_serveurs.app_context():
        ss.set_many(1, {"ACE_BOT_NAME": "Commissaire"})
        db.session.commit()
    r = admin_client.post("/settings/propager", data={
        "source_id": "1", "keys": "ACE_BOT_NAME", "targets": "2",
    })
    assert r.status_code in (200, 302)
    with deux_serveurs.app_context():
        assert ss.get(2, "ACE_BOT_NAME") == "Commissaire"


def test_propager_sans_cible_ne_fait_rien(deux_serveurs, admin_client):
    r = admin_client.post("/settings/propager", data={"source_id": "1", "keys": "ACE_BOT_NAME"})
    assert r.status_code == 400


def test_propager_refuse_un_serveur_inconnu(deux_serveurs, admin_client):
    from app.models import ServerSetting
    r = admin_client.post("/settings/propager", data={
        "source_id": "1", "keys": "ACE_BOT_NAME", "targets": "999",
    })
    assert r.status_code == 400
    with deux_serveurs.app_context():
        assert ServerSetting.query.filter_by(server_id=999).count() == 0
