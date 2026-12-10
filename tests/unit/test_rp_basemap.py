"""Fond de la carte RP : routes de la carte libre lues dans un content.kspkg (faux paquet au format du jeu)."""
import struct
import time

import pytest

from app.services.mod_scanner import XOR_KEY, _xor


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _field(f, payload):
    return _varint(f << 3 | 2) + _varint(len(payload)) + payload


def _num(f, n):
    return _varint(f << 3) + _varint(n)


def _road(rid, kind, pts, back=False):
    meta = _num(1, rid) + _num(2, kind) + (_num(3, 1) if back else b"")
    packed = b"".join(struct.pack("<10f", i, x, 600.0, z, 0, 1, 0, 1, 0, 0) for i, (x, z) in enumerate(pts))
    return _field(1, _field(1, meta) + _field(2, _field(1, packed)))


def _f3(x, y, z):
    return b"".join(_varint(i << 3 | 5) + struct.pack("<f", v) for i, v in ((1, x), (2, y), (3, z)))


def _spline(name, pts):
    point = lambda x, z: _field(3, _field(1, _field(1, _f3(x, 620.0, z)) + _field(3, _f3(1.0, 1.0, 1.0))))
    body = _field(1, name.encode()) + _field(4, _field(3, _f3(1.0, 1.0, 1.0))) + _field(50, _field(108, _field(1, b"".join(point(x, z) for x, z in pts))))
    return _field(2, body)


def _kspkg(path, files):
    """files : {nom: contenu} ; contenu chiffré, table de 0x2000000 octets en fin de fichier."""
    blob, entries, off = bytearray(), bytearray(), 0
    for name, data in files.items():
        blob += _xor(data, XOR_KEY) + b"\0" * (-len(data) % 8)
        e = bytearray(0x100)
        e[:len(name)] = name.encode()
        struct.pack_into("<iHh", e, 0xE0, 0, 0x100, len(name))
        struct.pack_into("<QQ", e, 0xF0, len(data), off)
        entries += e
        off = len(blob)
    table = bytes(entries) + b"\0" * (0x2000000 - len(entries))
    path.write_bytes(bytes(blob) + _xor(table, XOR_KEY))


CURVE = [(float(i), (i / 10.0) ** 2) for i in range(0, 101)]   # parabole : la simplification garde la courbe
STRAIGHT = [(1000.0 + i, 50.0) for i in range(0, 200)]          # droite : deux points suffisent


@pytest.fixture(scope="module")
def pkg(tmp_path_factory):
    p = tmp_path_factory.mktemp("kspkg") / "content.kspkg"
    roads = _road(1, 2, CURVE) + _road(2, 2, CURVE[::-1], back=True) + _road(3, 1, STRAIGHT) + _field(2, _field(1, b"\x01" * 16))
    scene = _field(1, b"Spline") + _spline("track_center_spline_fr_1", [(10, 20), (30, 40), (50, 10)]) + _spline("other", [(0, 0), (1, 1)])
    _kspkg(p, {"content\\tracks\\monza\\monza.track": b"x" * 13,
               "content\\tracks\\eifel\\traffic.roadcache": roads,
               "content\\tracks\\eifel\\containers\\ui_splines.scene": scene})
    return p


def test_routes_et_boucle_lues_dans_le_paquet(pkg):
    from app.rp import basemap
    d = basemap.build(pkg)
    assert [r["k"] for r in d["roads"]] == [2, 1]                    # voie de retour écartée
    curve, straight = (r["p"] for r in d["roads"])
    assert straight == [1000.0, 50.0, 1199.0, 50.0]
    assert 3 < len(curve) // 2 < 20 and curve[:2] == [0.0, 0.0] and curve[-2:] == [100.0, 100.0]
    for i in range(0, len(curve) - 2, 2):                            # chaque segment reste à moins de SIMPLIFY_M de la courbe
        for x, z in CURVE:
            if curve[i] < x < curve[i + 2]:
                u = (x - curve[i]) / (curve[i + 2] - curve[i])
                assert abs(curve[i + 1] + u * (curve[i + 3] - curve[i + 1]) - z) <= basemap.SIMPLIFY_M + 0.1
    assert d["loop"] == [[10.0, 20.0, 30.0, 40.0, 50.0, 10.0]]
    assert d["bounds"] == [0.0, 0.0, 1199.0, 100.0]


def test_paquet_sans_carte_libre(tmp_path):
    from app.rp import basemap
    p = tmp_path / "content.kspkg"
    _kspkg(p, {"content\\tracks\\monza\\monza.track": b"x"})
    with pytest.raises(LookupError):
        basemap.build(p)


def test_lecture_en_fond_puis_cache(pkg, tmp_path, monkeypatch, admin_client):
    from app.rp import basemap
    monkeypatch.setenv("KSPKG_PATH", str(pkg))
    monkeypatch.setattr(basemap, "_cache_path", lambda: tmp_path / "rp_basemap.json.gz")
    monkeypatch.setattr(basemap, "_state", {"data": None, "error": None, "running": False})
    with admin_client.app.app_context():
        data, state = basemap.get()
        for _ in range(100):
            if state != "building":
                break
            time.sleep(0.05)
            data, state = basemap.get()
        assert state == "ok" and len(data["roads"]) == 2
        assert (tmp_path / "rp_basemap.json.gz").is_file()
        monkeypatch.setattr(basemap, "_state", {"data": None, "error": None, "running": False})
        monkeypatch.setattr(basemap, "build", lambda p: pytest.fail("relu alors que le cache est à jour"))
        assert basemap.get()[1] == "ok"
        monkeypatch.setenv("KSPKG_PATH", str(tmp_path / "absent.kspkg"))
        monkeypatch.setattr(basemap, "_state", {"data": None, "error": None, "running": False})
        assert basemap.get() == (None, "missing")


def test_route_reservee_au_staff(admin_client, monkeypatch):
    from app.rp import basemap
    monkeypatch.setenv("RP_ENABLED", "1")
    monkeypatch.setattr(basemap, "get", lambda: ({"roads": [], "loop": [], "bounds": [0, 0, 1, 1]}, "ok"))
    r = admin_client.get("/admin/rp/api/basemap")
    assert r.status_code == 200 and r.get_json()["state"] == "ok"
    assert admin_client.application.test_client().get("/admin/rp/api/basemap").status_code in (302, 401, 403)
