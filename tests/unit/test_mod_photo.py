"""Photo de la voiture tirée d'un mod : paquet synthétique (vignette brute), image d'admin jamais remplacée, repli sans erreur."""
import io
import struct

import pytest
from PIL import Image

from app.services import mod_scanner as ms

CAR = "ks_essai"
THUMB = rf"content\cars\{CAR}\generated\thumbnails\{CAR}-preset_essai_mech_1-preset_essai_visual_1"


def _pack(path, thumb_bytes=ms._THUMB_BYTES):
    """.kspkg minimal : données, puis table de 32 Mo (fichier creux)."""
    table = ms.FILE_TABLE_SIZES[1]
    raw = bytearray(Image.new("RGBA", (512, 512), (0, 0, 0, 0)).tobytes())
    for y in range(200, 300):
        raw[(y * 512 + 100) * 4:(y * 512 + 400) * 4] = bytes((255, 0, 0, 255)) * 300
    data = bytes(raw)[:thumb_bytes]
    rows = [(rf"content\cars\{CAR}\presets\preset_essai_mech_1.mechanicalcarpreset", 0, 0),
            (THUMB + ".texture", 12, 0), (THUMB + ".texturemips", thumb_bytes, 0)]
    with open(path, "wb") as f:
        f.write(data)
        f.truncate(len(data) + table)
        f.seek(len(data))
        for name, size, off in rows:
            n = name.encode()
            f.write(ms._xor(n.ljust(0xE0, b"\0") + struct.pack("<iHhQQQ", 0, 0, len(n), 0, size, off), ms.XOR_KEY))
        f.write(ms._xor(bytes(ms.ENTRY_SIZE), ms.XOR_KEY))
    return path


@pytest.fixture
def mods(tmp_path, monkeypatch):
    monkeypatch.setattr(ms, "_mods_dir", lambda: tmp_path)
    ms._no_photo.clear()
    return tmp_path


def test_photo_extraite_et_posee(mods):
    _pack(mods / "essai.kspkg")
    entry = ms.list_mods()[0]
    assert entry["ok"] and entry["coverImage"] == "essai.cover.webp"
    img = Image.open(mods / "essai.cover.webp").convert("RGB")
    assert img.size == (752, 423)
    r, g, b = img.getpixel((376, 240))
    assert r > 200 and g < 60 and b < 60                       # la voiture
    assert all(abs(c - d) < 8 for c, d in zip(img.getpixel((5, 5)), ms._PHOTO_BG))  # le fond


def test_image_d_admin_gardee_et_logo_remplace(mods):
    _pack(mods / "essai.kspkg")
    Image.new("RGB", (300, 200)).save(mods / "essai.cover.png")
    assert ms.list_mods()[0]["coverImage"] == "essai.cover.png"
    Image.new("RGB", (128, 128)).save(mods / "essai.cover.png")  # logo posé par l'ancien repli
    assert ms.list_mods()[0]["coverImage"] == "essai.cover.webp"
    assert not (mods / "essai.cover.png").exists()


def test_vignette_inconnue_sans_erreur_ni_relecture(mods, monkeypatch):
    _pack(mods / "essai.kspkg", thumb_bytes=4096)
    assert ms.list_mods()[0]["coverImage"] is None
    monkeypatch.setattr(ms, "extract_car_photo", lambda *a: pytest.fail("déjà essayé"))
    assert ms.list_mods()[0]["coverImage"] is None


def test_vignette_de_la_voiture_d_origine_ecartee(mods, monkeypatch):
    import hashlib
    import json
    assert len(json.loads(ms._OFFICIAL_THUMBS.read_text())) > 200
    raw = _pack(mods / "essai.kspkg").read_bytes()[:ms._THUMB_BYTES]
    f = mods / "officielles.json"
    f.write_text(json.dumps([hashlib.sha1(raw).hexdigest()[:16]]))
    monkeypatch.setattr(ms, "_OFFICIAL_THUMBS", f)
    assert ms.list_mods()[0]["coverImage"] is None   # pas la photo d'une autre voiture


def test_bc7_lu_par_pillow():
    # bloc BC7 mode 5, couleur unie : seize tuiles identiques
    img = ms._bc7_tiles(bytes(1 << 20))
    assert img.size == (1024, 1024)
    buf = io.BytesIO()
    img.save(buf, "WEBP")
    assert buf.tell() > 0


def test_photos_livrees(admin_client):
    from pathlib import Path
    media = Path(ms.__file__).parents[2] / "media"
    for p in list((media / "cars").glob("*.webp")) + list((media / "circuits").glob("*.webp")):
        with Image.open(p) as img:
            assert abs(img.width / img.height - 16 / 9) < 0.02, p.name
    with admin_client.app.test_request_context():
        from flask import url_for
        assert "v=" in url_for("serve_media", filename="cars/x.webp")  # cache du navigateur renouvelé à chaque version
