"""Pack de carte Eifel déposé par le propriétaire (fabriqué par mappack_tool.py, servi en mappack_eifel.py, sur le PC qui a le jeu).

Le paquet du serveur dédié n'a que le trafic ; le fond rendu par le jeu, les villages et les lieux ne sont que
dans le jeu complet. Le zip est contrôlé à l'entrée (frontière de confiance : fichier envoyé par un navigateur),
puis rangé dans data/rp_mappack/ : pack.json (calage de l'image, villages, lieux, Nordschleife) et fond.jpg.
"""
from __future__ import annotations

import io
import json
import math
import os
import shutil
import threading
import zipfile
from pathlib import Path

MAX_ZIP = 48 * 1024 * 1024
MAX_IMAGE = 40 * 1024 * 1024
MAX_JSON = 4 * 1024 * 1024
MAX_SIDE = 16384
MAX_ITEMS = 2000
MAX_LOOP_POINTS = 40000
WORLD = 100_000.0   # |x|, |z| plausibles (m)
POI_KINDS = {"meet", "landmark", "hotel", "restaurant", "statue", "gas", "garage"}

_lock = threading.Lock()
_cache: dict = {"meta": None, "stamp": None}


class PackError(ValueError):
    """pack refusé ; le message est un code court renvoyé au navigateur."""


def _dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "data" / "rp_mappack"


BUNDLED = Path(__file__).resolve().parent / "mappack_eifel"   # carte Eifel livrée avec le panneau (décision Florian 10/12)


def _active() -> Path:
    """pack déposé s'il est complet, sinon celui livré avec le panneau."""
    d = _dir()
    return d if (d / "pack.json").is_file() and (d / "fond.jpg").is_file() else BUNDLED


def _num(v, lo: float = -WORLD, hi: float = WORLD) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise PackError("bad_number")
    return float(v)


def _name(v) -> str:
    if not isinstance(v, str) or not v.strip() or len(v) > 80:
        raise PackError("bad_name")
    return v.strip()


def _items(v, n: int = MAX_ITEMS) -> list:
    if not isinstance(v, list) or len(v) > n:
        raise PackError("bad_list")
    return v


def validate(meta: object) -> dict:
    """pack.json nettoyé : seuls les champs connus, bornés ; PackError sinon."""
    if not isinstance(meta, dict) or meta.get("format") != "evopanel-mappack" or meta.get("version") != 1:
        raise PackError("bad_format")
    if meta.get("map") != "eifel":
        raise PackError("bad_map")
    im = meta.get("image")
    if not isinstance(im, dict) or im.get("file") != "fond.jpg":
        raise PackError("bad_image")
    image = {"file": "fond.jpg", "x0": _num(im.get("x0")), "z0": _num(im.get("z0")), "m_per_px": _num(im.get("m_per_px"), 0.25, 64),
             "width": int(_num(im.get("width"), 1, MAX_SIDE)), "height": int(_num(im.get("height"), 1, MAX_SIDE))}
    labels = []
    for x in _items(meta.get("labels", [])):
        if not isinstance(x, dict) or x.get("kind") not in (1, 2):
            raise PackError("bad_label")
        labels.append({"name": _name(x.get("name")), "kind": x["kind"], "x": _num(x.get("x")), "z": _num(x.get("z"))})
    poi = []
    for x in _items(meta.get("poi", [])):
        if not isinstance(x, dict) or x.get("kind") not in POI_KINDS:
            raise PackError("bad_poi")
        poi.append({"name": _name(x.get("name")), "kind": x["kind"], "x": _num(x.get("x")), "z": _num(x.get("z"))})
    loop, total = [], 0
    for line in _items(meta.get("loop", []), 50):
        if not isinstance(line, list) or len(line) % 2 or len(line) < 4:
            raise PackError("bad_loop")
        total += len(line) // 2
        if total > MAX_LOOP_POINTS:
            raise PackError("bad_loop")
        loop.append([_num(c) for c in line])
    return {"format": "evopanel-mappack", "version": 1, "map": "eifel", "image": image,
            "labels": labels, "poi": poi, "loop": loop}


def _member(z: zipfile.ZipFile, name: str, limit: int) -> bytes:
    info = z.getinfo(name)
    if info.file_size > limit:
        raise PackError("too_big")
    with z.open(info) as f:
        data = f.read(limit + 1)   # la taille annoncée peut mentir : lecture bornée
    if len(data) > limit:
        raise PackError("too_big")
    return data


def read_zip(blob: bytes) -> tuple[dict, bytes]:
    """(pack.json validé, octets du JPEG) ; PackError si le zip n'est pas un pack valable."""
    if len(blob) > MAX_ZIP:
        raise PackError("too_big")
    try:
        z = zipfile.ZipFile(io.BytesIO(blob))
        names = set(z.namelist())
    except (zipfile.BadZipFile, ValueError):
        raise PackError("not_zip") from None
    if names != {"pack.json", "fond.jpg"}:
        raise PackError("bad_members")
    try:
        meta = validate(json.loads(_member(z, "pack.json", MAX_JSON).decode("utf-8")))
        jpg = _member(z, "fond.jpg", MAX_IMAGE)
    except (zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError, RuntimeError):
        raise PackError("bad_zip") from None
    from PIL import Image   # garde de Pillow contre les images géantes laissée telle quelle (réglage global du processus)
    try:
        with Image.open(io.BytesIO(jpg)) as img:
            if img.format != "JPEG" or img.size != (meta["image"]["width"], meta["image"]["height"]):
                raise PackError("bad_image")
            img.verify()
    except PackError:
        raise
    except Exception:
        raise PackError("bad_image") from None
    return meta, jpg


def install(blob: bytes) -> dict:
    """contrôle puis remplace le pack en place (dossier neuf, bascule par renommage)."""
    meta, jpg = read_zip(blob)
    d = _dir()
    tmp = d.with_name(d.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    (tmp / "fond.jpg").write_bytes(jpg)
    (tmp / "pack.json").write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    old = d.with_name(d.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if d.exists():
        os.replace(d, old)
    os.replace(tmp, d)
    shutil.rmtree(old, ignore_errors=True)
    with _lock:
        _cache.update(meta=None, stamp=None)
    return meta


def remove() -> None:
    shutil.rmtree(_dir(), ignore_errors=True)
    with _lock:
        _cache.update(meta=None, stamp=None)


def image_path() -> Path | None:
    p = _active() / "fond.jpg"
    return p if p.is_file() else None


def get() -> dict | None:
    """pack.json en place (relu si le fichier a changé), None sans pack."""
    p = _active() / "pack.json"
    try:
        st = p.stat()
    except OSError:
        return None
    stamp = (st.st_size, st.st_mtime_ns)
    with _lock:
        if _cache["stamp"] == stamp:
            return _cache["meta"]
    try:
        meta = validate(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
    meta["stamp"] = stamp[1]
    with _lock:
        _cache.update(meta=meta, stamp=stamp)
    return meta
