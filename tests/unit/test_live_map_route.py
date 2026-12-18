"""Page et API de la carte live du freeroam (/live/carte, /api/live/carte)."""
import pytest


def test_api_carte_reservee_a_l_administration():
    """La carte montre la position et le pseudo de chaque joueur : anonyme, c'est 403."""
    from app import create_app
    app = create_app()
    app.config["WTF_CSRF_ENABLED"] = False
    with app.test_client() as anon:
        assert anon.get("/api/live/carte?server=1").status_code == 403
        assert anon.get("/live/carte", follow_redirects=False).status_code in (301, 302)


def test_api_carte_renvoie_les_deux_sources(admin_client, monkeypatch):
    from app.services import ace_tcp_client
    monkeypatch.setattr(ace_tcp_client, "is_connected", lambda sid: True)
    monkeypatch.setattr(ace_tcp_client, "car_positions", lambda sid, within=None: [
        dict(server_id=sid, num=1, steam_id="7656119", name="Pilote", source="udp",
             x=10.0, y=5.0, z=20.0, heading=0.5, speed=88.0, rpm=4000, gear=3, age=0.2, trail=[[9.0, 19.0]]),
        dict(server_id=sid, num=2, steam_id="", name="#2", source="map",
             x=-1500.0, y=None, z=4200.0, heading=-1.2, speed=None, rpm=None, gear=None, age=1.0, trail=[]),
    ])
    r = admin_client.get("/api/live/carte?server=1")
    assert r.status_code == 200
    d = r.get_json()
    assert d["ok"] is True and d["connected"] is True and d["server"] == 1
    assert [c["source"] for c in d["cars"]] == ["udp", "map"]
    assert d["cars"][1]["speed"] is None
    # le pack livré avec le panneau donne le calage du fond
    assert d["image"] is None or {"x0", "z0", "m_per_px", "width", "height", "url"} <= set(d["image"])


def test_page_carte_s_affiche(admin_client):
    r = admin_client.get("/live/carte?server=1")
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert 'id="fm-svg"' in body and "live-map.js" in body
