"""Pack de carte Eifel : fabrication par app/rp/mappack_tool.py (faux paquet client au format du jeu), contrôle du zip
à l'entrée du panel, dépôt réservé au propriétaire, fond servi à la carte du staff."""
import importlib.util
import io
import json
import struct
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from tests.unit.test_rp_basemap import _f3, _field, _kspkg, _num, _spline

ROOT = Path(__file__).resolve().parents[2]


def _tool():
    spec = importlib.util.spec_from_file_location("mappack_eifel", ROOT / "app" / "rp" / "mappack_tool.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _texture(w, h, fmt, tw, th):
    tiling = _num(1, tw) + _num(2, th)
    return _num(1, w) + _num(2, h) + _num(4, fmt) + _field(12, tiling)


def _place(iid, name, x, z, kind=None, town=None):
    card = _field(1, b"icon") + _field(3, name.encode())
    if kind is not None:
        card += _num(14, kind)
    if town is not None:
        card += _num(32, town)
    body = (_field(1, iid.encode()) + _field(4, _field(1, _f3(x, 500.0, z)))
            + _field(50, _field(112, _field(1000, _field(2, _field(127, card))))))
    return _field(2, body)


CHART = "content\\tracks\\eifel\\generated\\chart\\"


@pytest.fixture(scope="module")
def client_pkg(tmp_path_factory):
    files = {}
    bc1 = b"\0" * (512 * 256 // 2) * 8          # 1024² BC1 en tuiles 512×256 : noir opaque
    bc3 = b"\0" * (256 * 256) * 16              # 1024² BC3 en tuiles 256² : transparent
    for x, y in ((0, 0), (-1, 0)):
        files[f"{CHART}background_3_{x}_{y}.texture"] = _texture(1024, 1024, 13, 512, 256)
        files[f"{CHART}background_3_{x}_{y}.texturemips"] = bc1
        files[f"{CHART}roads_3_{x}_{y}.texture"] = _texture(1024, 1024, 17, 256, 256)
        files[f"{CHART}roads_3_{x}_{y}.texturemips"] = bc3
    for x, y in ((-2, 0), (1, 3)):   # emprise des routes : niveau 0 (512 m par tuile), noms seulement
        files[f"{CHART}roads_0_{x}_{y}.texture"] = _texture(1024, 1024, 17, 256, 256)
    files["content\\tracks\\eifel\\containers\\gameplay_content\\area_1\\area_1_poi\\area_1_poi.scene"] = (
        _place("label_adenau", "Adenau", 1482.4, 851.3, kind=23, town=2)
        + _place("label_wirft", "Wirft", -3850.4, 1955.6, kind=23, town=1)
        + _place("poi_landmark_castle", "Burgruine Nürburg", 3099.0, 4813.0, kind=7)
        + _place("poi_gas_adenau", "Adenau Tankstelle", 2790.0, 1332.0)
        + _place("poi_other", "Sans type", 0.0, 0.0))
    files["content\\tracks\\eifel\\containers\\ui_splines.scene"] = _spline("track_center_spline_fr_1", [(0.0, 0.0), (10.0, 5.0), (20.0, 0.0)])
    p = tmp_path_factory.mktemp("client") / "content.kspkg"
    _kspkg(p, files)
    return p


@pytest.fixture(scope="module")
def pack_zip(client_pkg):
    tool = _tool()
    jpg, meta = tool.build(tool.Package(client_pkg), 3)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("pack.json", json.dumps(meta))
        z.writestr("fond.jpg", jpg)
    return buf.getvalue(), meta


def test_outil_fabrique_le_pack(pack_zip):
    blob, meta = pack_zip
    im = meta["image"]
    # tuiles de routes du niveau 0 de x -2 à 1, y 0 à 3 → [-1024, 1024] × [0, 2048] m, ± 1 km
    assert (im["x0"], im["z0"], im["m_per_px"]) == (-2024, -1000, 4.0)
    assert (im["width"], im["height"]) == (4048 // 4, 4048 // 4)
    assert meta["labels"] == [{"name": "Adenau", "kind": 2, "x": 1482.4, "z": 851.3}, {"name": "Wirft", "kind": 1, "x": -3850.4, "z": 1955.6}]
    assert [(p["name"], p["kind"]) for p in meta["poi"]] == [("Burgruine Nürburg", "landmark"), ("Adenau Tankstelle", "gas")]
    assert meta["loop"] == [[0.0, 0.0, 10.0, 5.0, 20.0, 0.0]]
    jpg = zipfile.ZipFile(io.BytesIO(blob)).read("fond.jpg")
    img = Image.open(io.BytesIO(jpg)).convert("RGB")
    # tuiles du niveau 3 (4096 m) en y = 0 : à partir de px (0 + 1000) / 4 = 250 → fond du jeu (noir ici) ; au-dessus : vert par défaut
    assert max(img.getpixel((10, 300))) < 20
    assert img.getpixel((10, 10))[1] > 40


def test_pack_accepte(pack_zip):
    from app.rp import mappack
    meta, jpg = mappack.read_zip(pack_zip[0])
    assert meta["poi"][0]["name"] == "Burgruine Nürburg" and jpg[:2] == b"\xff\xd8"


def _rezip(blob, **changes):
    src = zipfile.ZipFile(io.BytesIO(blob))
    files = {n: src.read(n) for n in src.namelist()}
    for k, v in changes.items():
        name = k.replace("_", ".")
        if v is None:
            files.pop(name)
        else:
            files[name] = v
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)
    return out.getvalue()


@pytest.mark.parametrize("mutate,code", [
    (lambda b, m: b"pas un zip", "not_zip"),
    (lambda b, m: _rezip(b, extra_sh=b"x"), "bad_members"),
    (lambda b, m: _rezip(b, fond_jpg=None), "bad_members"),
    (lambda b, m: _rezip(b, pack_json=json.dumps(dict(m, version=2)).encode()), "bad_format"),
    (lambda b, m: _rezip(b, pack_json=json.dumps(dict(m, image=dict(m["image"], width=5))).encode()), "bad_image"),
    (lambda b, m: _rezip(b, pack_json=json.dumps(dict(m, poi=[{"name": "x", "kind": "bomb", "x": 0, "z": 0}])).encode()), "bad_poi"),
    (lambda b, m: _rezip(b, pack_json=json.dumps(dict(m, labels=[{"name": "x" * 81, "kind": 1, "x": 0, "z": 0}])).encode()), "bad_name"),
    (lambda b, m: _rezip(b, pack_json=json.dumps(dict(m, loop=[[0, 0, 1e9, 0]])).encode()), "bad_number"),
    (lambda b, m: _rezip(b, fond_jpg=b"GIF89a"), "bad_image"),
])
def test_pack_refuse(pack_zip, mutate, code):
    from app.rp import mappack
    with pytest.raises(mappack.PackError) as e:
        mappack.read_zip(mutate(*pack_zip))
    assert str(e.value) == code


def test_pack_trop_gros_decompresse(monkeypatch, pack_zip):
    """taille décompressée bornée : un zip qui gonfle est refusé sans tout lire."""
    from app.rp import mappack
    monkeypatch.setattr(mappack, "MAX_JSON", 100)
    with pytest.raises(mappack.PackError, match="too_big"):
        mappack.read_zip(pack_zip[0])


def test_depot_affichage_retrait(admin_client, monkeypatch, tmp_path, pack_zip):
    from app.rp import mappack
    monkeypatch.setenv("RP_ENABLED", "1")
    monkeypatch.setattr(mappack, "_dir", lambda: tmp_path / "rp_mappack")
    monkeypatch.setattr(mappack, "BUNDLED", tmp_path / "aucun")   # sans la carte livrée : dépôt seul
    monkeypatch.setattr(mappack, "_cache", {"meta": None, "stamp": None})
    from app.rp import basemap
    monkeypatch.setattr(basemap, "get", lambda: (None, "missing"))
    d = admin_client.get("/admin/rp/api/basemap").get_json()
    assert d["pack"] is None and d["can_upload"] is True
    assert admin_client.get("/admin/rp/api/basemap/image").status_code == 404
    r = admin_client.post("/admin/rp/api/basemap/pack", data={"pack": (io.BytesIO(b"nope"), "x.zip")}, content_type="multipart/form-data")
    assert r.status_code == 400 and r.get_json()["error"] == "not_zip"
    assert not (tmp_path / "rp_mappack").exists()
    r = admin_client.post("/admin/rp/api/basemap/pack", data={"pack": (io.BytesIO(pack_zip[0]), "eifel-mappack.zip")}, content_type="multipart/form-data")
    assert r.get_json() == {"ok": True, "labels": 2, "poi": 2}
    d = admin_client.get("/admin/rp/api/basemap").get_json()
    assert d["pack"]["image"]["m_per_px"] == 4.0 and d["pack"]["stamp"]
    img = admin_client.get("/admin/rp/api/basemap/image")
    assert img.status_code == 200 and img.mimetype == "image/jpeg" and img.data[:2] == b"\xff\xd8"
    assert admin_client.delete("/admin/rp/api/basemap/pack").get_json()["ok"]
    assert admin_client.get("/admin/rp/api/basemap").get_json()["pack"] is None


def test_depot_reserve_au_proprietaire(admin_client, monkeypatch, tmp_path, pack_zip):
    from app.models import AdminAccount
    from app.rp import mappack
    from app.services.database import db
    monkeypatch.setenv("RP_ENABLED", "1")
    monkeypatch.setattr(mappack, "_dir", lambda: tmp_path / "rp_mappack")
    with admin_client.application.app_context():
        a = AdminAccount.query.filter_by(username="superadmin").first()
        a.role = "admin"
        db.session.commit()
    try:
        r = admin_client.post("/admin/rp/api/basemap/pack", data={"pack": (io.BytesIO(pack_zip[0]), "p.zip")}, content_type="multipart/form-data")
        assert r.status_code == 403
        assert admin_client.delete("/admin/rp/api/basemap/pack").status_code == 403
        assert not (tmp_path / "rp_mappack").exists()
    finally:
        with admin_client.application.app_context():
            a = AdminAccount.query.filter_by(username="superadmin").first()
            a.role = "superadmin"
            db.session.commit()
    anon = admin_client.application.test_client()
    assert anon.get("/admin/rp/api/basemap/image").status_code in (302, 401, 403)


def test_outil_telechargeable(admin_client, monkeypatch):
    """le propriétaire récupère l'outil depuis son panel ; il ne dépend pas du panel (lancé seul sur le PC du jeu)."""
    monkeypatch.setenv("RP_ENABLED", "1")
    r = admin_client.get("/admin/rp/api/basemap/tool")
    assert r.status_code == 200 and "mappack_eifel.py" in r.headers["Content-Disposition"]
    src = r.data.decode("utf-8")
    assert "def main()" in src and "from app" not in src and "import app" not in src
