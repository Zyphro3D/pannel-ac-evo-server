"""Réglages du jeu de rôle dans Paramètres → Notifications : affichés, enregistrés, jeton jamais réaffiché."""
import json
import os
from pathlib import Path


def test_carte_rp_affichee_sans_reafficher_le_jeton(admin_client):
    import app as app_pkg
    p = Path(app_pkg._SETTINGS_PATH)
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    data["RP_DISCORD_BOT_TOKEN"] = "jeton-secret-de-test"
    p.write_text(json.dumps(data), encoding="utf-8")
    os.environ["RP_DISCORD_BOT_TOKEN"] = "jeton-secret-de-test"
    page = admin_client.get("/settings?tab=rp").get_data(as_text=True)
    assert 'id="rp"' in page and 'name="RP_ENABLED"' in page
    assert "jeton-secret-de-test" not in page
    # La monnaie a quitté cette page (Jeu de rôle → Barèmes) : un seul endroit par réglage.
    assert 'name="RP_CURRENCY"' not in page


def test_enregistrement_garde_le_jeton_si_vide(admin_client):
    import app as app_pkg
    os.environ["RP_DISCORD_BOT_TOKEN"] = "jeton-secret-de-test"
    r = admin_client.post("/settings?tab=notifications", data={
        "_tab": "notifications", "RP_ENABLED": "true", "RP_REQUIRE_CONNECTED": "false",
        "RP_DISCORD_BOT_TOKEN": ""})
    assert r.status_code in (200, 302)
    saved = json.loads(Path(app_pkg._SETTINGS_PATH).read_text(encoding="utf-8"))
    assert saved.get("RP_ENABLED") == "true" and saved.get("RP_REQUIRE_CONNECTED") == "false"
    assert saved.get("RP_DISCORD_BOT_TOKEN") == "jeton-secret-de-test"
    # La monnaie n'est plus un champ de cette page (Jeu de rôle → Barèmes) : rien n'y est écrit.
    assert "RP_CURRENCY" not in saved
