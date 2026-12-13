"""Comptes, commandes en direct et réactions des spectateurs : ce qu'un mot de passe ouvre, ce que le
journal d'audit garde, ce qu'un visiteur peut faire écrire dans le jeu."""
import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from app.services import ace_tcp_client as tcp

PWD, NEW = "Pilote-1234!", "Nouveau-1234!"


@pytest.fixture
def app(admin_client):
    from app.routes import auth
    auth._bf_state.clear()
    yield admin_client.app
    auth._bf_state.clear()


@pytest.fixture
def pilote(app):
    """Identifiant d'un pilote validé ; lui et ses comptes admin disparaissent après le test."""
    from app.models import AdminAccount, Driver, DriverStatus
    from app.services.database import db
    with app.app_context():
        d = Driver(ingame_name="Jumeau", email="jumeau@exemple.fr", status=DriverStatus.APPROVED)
        d.set_password(PWD)
        db.session.add(d)
        db.session.commit()
        did = d.id
    yield did
    with app.app_context():
        AdminAccount.query.filter_by(email="jumeau@exemple.fr").delete()
        Driver.query.filter_by(id=did).delete()
        db.session.commit()


def _connexion(app, nom, pwd):
    """Adresse d'arrivée après la connexion, ou None si elle est refusée."""
    r = app.test_client().post("/login", data={"username": nom, "password": pwd})
    return r.headers["Location"] if r.status_code == 302 else None


def _journal(app, action):
    from app.models import AuditLog
    with app.app_context():
        return [(r.actor, r.target, r.detail, r.ok)
                for r in AuditLog.query.filter_by(action=action).order_by(AuditLog.id)]


# ── Mots de passe des comptes admin ──────────────────────────────────────────

def test_compte_admin_refuse_un_mot_de_passe_faible(admin_client, app):
    from app.models import AdminAccount
    from app.services.database import db
    admin_client.post("/accounts/create", data={"username": "tropfaible", "password": "a", "role": "admin"})
    with app.app_context():
        assert AdminAccount.par_nom("tropfaible") is None
    admin_client.post("/accounts/create", data={"username": "solide", "password": PWD, "role": "admin"})
    with app.app_context():
        aid = AdminAccount.par_nom("solide").id
    admin_client.post(f"/accounts/{aid}/edit", data={"username": "renomme", "password": "a", "role": "admin"})
    assert _connexion(app, "solide", PWD) and not _connexion(app, "solide", "a")
    # Sans nouveau mot de passe, le reste de la fiche s'enregistre toujours.
    admin_client.post(f"/accounts/{aid}/edit", data={"username": "renomme", "password": "", "role": "admin"})
    assert _connexion(app, "renomme", PWD)
    with app.app_context():
        db.session.delete(db.session.get(AdminAccount, aid))
        db.session.commit()


def test_pilote_promu_les_deux_mots_de_passe_restent_lies(admin_client, app, pilote):
    from app.models import AdminAccount, Driver
    from app.services.database import db
    assert admin_client.post("/accounts/role",
                             data={"kind": "pilot", "id": pilote, "new_role": "admin"}).get_json()["ok"]
    with app.app_context():
        d = db.session.get(Driver, pilote)
        d.reset_token = hashlib.sha256(b"jeton").hexdigest()
        d.reset_token_expires = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)
        db.session.commit()
    app.test_client().post("/reset-password/jeton", data={"password": NEW, "confirm": NEW})
    assert _connexion(app, "jumeau@exemple.fr", PWD) is None
    assert _connexion(app, "jumeau@exemple.fr", NEW).endswith("/server")
    # Dans l'autre sens : un super-admin change le mot de passe du compte admin.
    with app.app_context():
        aid = AdminAccount.query.filter_by(email="jumeau@exemple.fr").one().id
    admin_client.post(f"/accounts/{aid}/edit", data={"username": "Jumeau", "password": "Encore-1234!", "role": "admin"})
    with app.app_context():
        assert db.session.get(Driver, pilote).check_password("Encore-1234!")
        assert db.session.get(AdminAccount, aid).check_password("Encore-1234!")


def test_meme_mot_de_passe_sans_promotion_comptes_independants(app, pilote):
    from app.models import AdminAccount, Driver
    from app.services.database import db
    with app.app_context():
        a = AdminAccount(username="autre", email="jumeau@exemple.fr", role="admin")
        a.set_password(PWD)
        db.session.add(a)
        db.session.commit()
        db.session.get(Driver, pilote).set_password(NEW)
        db.session.commit()
        assert AdminAccount.par_nom("autre").check_password(PWD)


@pytest.mark.parametrize("nom", ["superadmin", "jumeau@exemple.fr", "personne"])
def test_connexion_refusee_meme_calcul_quel_que_soit_l_identifiant(app, pilote, monkeypatch, nom):
    """On compte les vérifications d'empreinte plutôt que les millisecondes."""
    import app.models as models
    from app.routes import auth
    appels, vrai = [], auth.check_password_hash

    def compte(h, p):
        appels.append(h)
        return vrai(h, p)
    monkeypatch.setattr(models, "check_password_hash", compte)
    monkeypatch.setattr(auth, "check_password_hash", compte)
    assert _connexion(app, nom, "Faux-12345!") is None
    assert len(appels) == 2


# ── Journal d'audit des commandes en direct ──────────────────────────────────

def test_commandes_en_direct_dans_le_journal(admin_client, app, monkeypatch):
    envoi = {"ok": True}
    monkeypatch.setattr(tcp, "send_admin_command", lambda t, s: (envoi["ok"], None if envoi["ok"] else "x"))
    monkeypatch.setattr(tcp, "get_driver_by_num", lambda n, s=1: {"name": "Bob"} if n == "7" else {})
    admin_client.post("/api/live/admin_cmd", json={"cmd": "kick", "car_num": "7"})
    assert _journal(app, "live.kick")[-1] == ("superadmin", "#7 Bob", '{"server": 1}', True)
    envoi["ok"] = False
    admin_client.post("/api/live/chat", json={"message": "\\add_time 7 5"})
    assert _journal(app, "live.add_time")[-1] == ("superadmin", "#7 Bob", '{"server": 1, "extra": "5"}', False)


def test_aucun_texte_de_tchat_ni_mot_de_passe_dans_le_journal(admin_client, app, monkeypatch):
    from app.models import AuditLog
    monkeypatch.setattr(tcp, "send_admin_command", lambda t, s: (True, None))
    monkeypatch.setattr(tcp, "send_chat", lambda *a, **k: True)
    avant = {a: len(_journal(app, a)) for a in ("live.chat", "live.admin_login", "live.command")}
    for texte in ("bonjour S3cretDuServeur", "\\admin S3cretDuServeur", "\\admni S3cretDuServeur",
                  "\\S3cretDuServeur", "\\ admin S3cretDuServeur"):
        assert admin_client.post("/api/live/chat", json={"message": texte}).get_json()["ok"]
    ajouts = {a: len(_journal(app, a)) - n for a, n in avant.items()}
    assert ajouts == {"live.chat": 1, "live.admin_login": 2, "live.command": 2}
    with app.app_context():
        for r in AuditLog.query.all():
            assert "S3cretDuServeur" not in f"{r.action} {r.target} {r.detail}"


# ── Réactions des spectateurs ────────────────────────────────────────────────

def test_reaction_seulement_vers_un_pilote_present(app, monkeypatch):
    from app.routes import live
    envois = []
    monkeypatch.setattr(tcp, "is_connected", lambda s: True)
    monkeypatch.setattr(tcp, "send_chat", lambda t, s: envois.append(t) or True)
    monkeypatch.setattr(live._live_state, "build_state_cached", lambda s: {"leaderboard": [{"name": "Bob"}, {}]})
    emoji = sorted(live._ALLOWED_REACTIONS)[0]
    for nom in ("Bob", "Bob est un tricheur", ""):
        assert app.test_client().post("/api/timing/react", json={"reaction": emoji, "driver": nom}).get_json()["ok"]
    assert envois[0].startswith("@Bob ") and "@" not in envois[1] and envois[1] == envois[2]


def test_etat_brut_du_direct_retire(admin_client):
    assert admin_client.get("/api/live/state").status_code == 404
    assert admin_client.get("/api/live/tcp_debug").status_code == 200
