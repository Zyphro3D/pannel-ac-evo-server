"""Ce que le nettoyage de la 2.11.2 ne doit ni casser ni laisser revenir."""
import re
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]


def test_adresses_retirees(admin_client):
    assert admin_client.get("/api/events/practice").status_code == 404
    assert admin_client.post("/accounts/1/delete").status_code == 404


def test_un_seul_message_temporaire_et_texte_echappe():
    """showToast écrit le message comme du texte ; une copie dans une page l'insérait en HTML."""
    js = (RACINE / "app/static/js/app.js").read_text(encoding="utf-8")
    assert "el.querySelector('span').textContent = msg" in js
    for f in (RACINE / "app/templates").rglob("*.html"):
        t = f.read_text(encoding="utf-8")
        assert 'x-data="toast"' not in t or "`<div x-data=\"toast\"" not in t, f.name
        # Entre apostrophes, « l'upload » arriverait en « l&#39;upload » : il faut tojson.
        assert not re.search(r"showToast\([^;\n]*'\{\{", t), f.name


def test_base_existante_avec_l_ancienne_table_mod(admin_client):
    """La classe Mod est partie, la table des installations existantes reste en place."""
    from sqlalchemy import text
    from app.services.database import db
    with admin_client.app.app_context():
        db.session.execute(text("CREATE TABLE IF NOT EXISTS mod (id INTEGER PRIMARY KEY, name VARCHAR(150))"))
        db.session.execute(text("INSERT INTO mod (name) VALUES ('ancien')"))
        db.session.commit()
        db.create_all()
        assert db.session.execute(text("SELECT COUNT(*) FROM mod")).scalar() == 1
        db.session.execute(text("DROP TABLE mod"))
        db.session.commit()


def test_plafond_horaire_de_gains_du_jeu_de_role(admin_client):
    from datetime import timedelta
    from app.rp import economy
    from app.rp.models import RpTransaction
    from app.models import _utcnow
    from app.services.database import db
    sid = "76561198000000777"
    with admin_client.app.app_context():
        def gain(montant, age_min):
            db.session.add(RpTransaction(steam_id=sid, amount=montant, kind="mission", actor="test",
                                         created_at=_utcnow() - timedelta(minutes=age_min)))
            db.session.commit()
        assert economy.room_to_earn(sid, 800, 1000) == 800
        gain(800, 10)
        assert economy.room_to_earn(sid, 800, 1000) == 200
        gain(200, 5)
        assert economy.room_to_earn(sid, 800, 1000) == 0
        RpTransaction.query.filter_by(steam_id=sid).delete()
        gain(800, 61)                                        # plus d'une heure : ne compte plus
        assert economy.room_to_earn(sid, 800, 1000) == 800
        RpTransaction.query.filter_by(steam_id=sid).delete()
        db.session.commit()
