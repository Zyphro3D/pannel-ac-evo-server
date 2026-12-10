"""Page Live, bloc admin : alerte sans mot de passe admin, bouton « Élever admin »."""


def test_alerte_mot_de_passe_admin_vide(admin_client, monkeypatch):
    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "")
    assert 'id="admin-no-password"' in admin_client.get("/timing").get_data(as_text=True)
    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "x")
    assert 'id="admin-no-password"' not in admin_client.get("/timing").get_data(as_text=True)


def test_elever_admin(admin_client, monkeypatch):
    from app.services import ace_tcp_client
    err = [None]
    monkeypatch.setattr(ace_tcp_client, "elevate_admin", lambda sid: err[0])
    assert admin_client.post("/api/live/bot/elevate-admin").get_json() == {"ok": True}
    err[0] = "no_password"
    r = admin_client.post("/api/live/bot/elevate-admin")
    assert r.status_code == 400 and r.get_json()["error"] == "no_password"
    anon = admin_client.application.test_client()
    assert anon.post("/api/live/bot/elevate-admin").status_code in (302, 401, 403)
