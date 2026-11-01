"""Bot Discord du RP : signature des interactions, liaison par code, commandes. Signataire Ed25519 de test en Python pur
(la bibliothèque cryptography n'est pas une dépendance du panneau)."""

import hashlib
import json
import time

import pytest

from app.services import ed25519 as E

SEED = bytes(range(32))
SID = "76561190000000001"
PEER = "76561190000000003"


def _keypair(seed=SEED):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:], E._enc(E._mul(E.B, a))


def sign(msg: bytes, seed=SEED) -> bytes:
    a, prefix, pub = _keypair(seed)
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % E.L
    R = E._enc(E._mul(E.B, r))
    k = int.from_bytes(hashlib.sha512(R + pub + msg).digest(), "little") % E.L
    return R + ((r + k * a) % E.L).to_bytes(32, "little")


PUB = _keypair()[2].hex()


@pytest.fixture
def rp(admin_client, monkeypatch):
    monkeypatch.setenv("RP_ENABLED", "1")
    monkeypatch.setenv("RP_DISCORD_PUBLIC_KEY", PUB)
    monkeypatch.delenv("RP_DISCORD_BOT_TOKEN", raising=False)
    from app.models import AdminAccount
    from app.services.database import db
    with admin_client.app.app_context():
        AdminAccount.query.filter_by(username="superadmin").first().steam_id = SID
        db.session.commit()
    return admin_client


def _post(c, payload, seed=SEED, ts=None, tamper=False):
    body = json.dumps(payload).encode()
    ts = str(int(time.time()) if ts is None else ts)
    sig = sign(ts.encode() + body, seed).hex()
    if tamper:
        body = body.replace(b"solde", b"garag")
    return c.post("/api/rp/v1/discord", data=body, content_type="application/json",
                  headers={"X-Signature-Ed25519": sig, "X-Signature-Timestamp": ts})


def _cmd(uid, name, locale="fr", **opts):
    return {"type": 2, "locale": locale, "member": {"user": {"id": uid}},
            "data": {"name": "rp", "options": [{"type": 1, "name": name,
                                                "options": [{"name": k, "value": v} for k, v in opts.items()]}]}}


def test_signature_controlee(rp):
    assert _post(rp, {"type": 1}).get_json() == {"type": 1}
    assert _post(rp, {"type": 1}, seed=b"\x01" * 32).status_code == 401           # autre clé
    assert _post(rp, _cmd("1", "solde"), tamper=True).status_code == 401           # corps modifié
    assert _post(rp, {"type": 1}, ts=int(time.time()) - 3600).status_code == 401  # rejouée trop tard


def test_liaison_puis_commandes(rp):
    c = rp
    c.post("/rp/api/consent", json={"accept": True})
    r = _post(c, _cmd("111", "solde")).get_json()
    assert r["data"]["flags"] == 64 and "pas lié" in r["data"]["content"]
    code = c.post("/rp/api/discord-code").get_json()["code"]
    assert "Code inconnu" in _post(c, _cmd("111", "lier", code="ZZZZ-ZZZZ")).get_json()["data"]["content"]
    assert "lié au compte RP" in _post(c, _cmd("111", "lier", code=code)).get_json()["data"]["content"]
    assert "Code inconnu" in _post(c, _cmd("111", "lier", code=code)).get_json()["data"]["content"]  # usage unique

    before = c.get("/rp/api/me").get_json()["balance"]  # la base est partagée avec les autres fichiers de tests
    c.post(f"/admin/rp/api/players/{SID}/adjust", json={"amount": 500, "note": "test"})
    txt = _post(c, _cmd("111", "solde")).get_json()["data"]["content"]
    assert f"**{before + 500} " in txt
    assert "Balance" in _post(c, _cmd("111", "solde", locale="en-US")).get_json()["data"]["content"]

    from app.rp.models import CONSENT_VERSION, RpPlayer
    from app.services.database import db
    with c.app.app_context():
        db.session.add(RpPlayer(steam_id=PEER, name="Ami", consent_version=CONSENT_VERSION, discord_id="222"))
        db.session.commit()
    assert "solde insuffisant" in _post(c, _cmd("111", "payer", joueur="222", montant=9999)).get_json()["data"]["content"]
    assert "Paiement envoyé" in _post(c, _cmd("111", "payer", joueur="222", montant=200)).get_json()["data"]["content"]
    assert "pas de compte RP" in _post(c, _cmd("111", "payer", joueur="333", montant=10)).get_json()["data"]["content"]
    with c.app.app_context():
        assert db.session.get(RpPlayer, PEER).balance == 200
    assert c.get("/rp/api/me").get_json()["balance"] == before + 300
    assert "Aucune amende" in _post(c, _cmd("111", "amendes")).get_json()["data"]["content"]


def test_sans_cle_publique_le_point_d_entree_n_existe_pas(rp, monkeypatch):
    monkeypatch.delenv("RP_DISCORD_PUBLIC_KEY")
    assert _post(rp, {"type": 1}).status_code == 404
