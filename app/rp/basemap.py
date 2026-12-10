"""Fond de la carte RP : réseau routier de la carte libre (Eifel), lu dans le content.kspkg du serveur.

Aucune donnée du jeu dans le dépôt : le panneau la tire du paquet installé sur la machine (comme
mod_scanner), une fois, puis la garde en cache dans data/ tant que le paquet ne change pas.
Sources dans le paquet (constatées en 0.10) :
- content\\tracks\\eifel\\traffic.roadcache : routes du trafic, protobuf. Entrée = champ 1
  {1: {1: id, 2: catégorie, 3: 1 sur la voie de retour}, 2: {1: points packés}} ; point = 10 float32
  (distance, x, altitude, z, 6 valeurs d'orientation). Les deux sens d'une route sont deux entrées.
- content\\tracks\\eifel\\containers\\ui_splines.scene : tracé de la Nordschleife (Touristenfahrten)
  dessiné par l'interface du jeu, « track_center_spline_fr_* ».
Repère : x, z du jeu, celui des positions envoyées par ZCoach.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import struct
import threading
from pathlib import Path

from app.services.mod_scanner import ENTRY_SIZE, FLAG_IS_DIRECTORY, XOR_KEY, _detect_table_size, _parse_entry, _xor

log = logging.getLogger(__name__)

VERSION = 1
ROADS = "content\\tracks\\eifel\\traffic.roadcache"
LOOP = "content\\tracks\\eifel\\containers\\ui_splines.scene"
FLAG_XOR = 0x100
SIMPLIFY_M = 2.0          # écart toléré entre le tracé simplifié et la route (m) : détail d'un plan de ville
CHUNK = 16 * 1024 * 1024  # multiple de 8 : la clé reste en phase d'un morceau à l'autre

_lock = threading.Lock()
_state: dict = {"data": None, "error": None, "running": False}


def _kspkg_path() -> Path:
    from flask import current_app
    return Path(os.environ.get("KSPKG_PATH") or Path(current_app.config.get("ACESERVER_DIR", "/aceserver")) / "content.kspkg")


def _cache_path() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "data" / "rp_basemap.json.gz"


# --- paquet -------------------------------------------------------------------------------------

def find_entries(path: Path, names: set[str]) -> dict[str, tuple[int, int, bool]]:
    """{nom: (taille, position, chiffré)} des fichiers demandés, lus dans la table du paquet."""
    out: dict[str, tuple[int, int, bool]] = {}
    size = path.stat().st_size
    with open(path, "rb") as f:
        table_size = _detect_table_size(f, size)
        if table_size is None:
            return out
        f.seek(size - table_size)
        table = _xor(f.read(table_size), XOR_KEY)
    wanted = {n.lower() for n in names}
    for i in range(table_size // ENTRY_SIZE):
        entry = table[i * ENTRY_SIZE:(i + 1) * ENTRY_SIZE]
        parsed = _parse_entry(entry)
        if parsed is None:
            break
        name, flags = parsed
        if flags & FLAG_IS_DIRECTORY or name.lower() not in wanted:
            continue
        fsize, offset = struct.unpack_from("<QQ", entry, 0xF0)
        out[name] = (fsize, offset, bool(flags & FLAG_XOR))
    return out


def read_entry(path: Path, entry: tuple[int, int, bool]) -> bytes:
    fsize, offset, xored = entry
    buf = bytearray()
    with open(path, "rb") as f:
        f.seek(offset)
        left = fsize
        while left:
            part = f.read(min(CHUNK, left))
            if not part:
                raise OSError("paquet tronqué")
            buf += _xor(part, XOR_KEY) if xored else part
            left -= len(part)
    return bytes(buf)


# --- protobuf brut ------------------------------------------------------------------------------

def _varint(b, i: int) -> tuple[int, int]:
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return r, i


def _fields(b, start: int = 0, end: int | None = None):
    """(champ, type, valeur ou (début, fin) pour un bloc), sans copie."""
    i, end = start, len(b) if end is None else end
    while i < end:
        k, i = _varint(b, i)
        f, t = k >> 3, k & 7
        if t == 0:
            v, i = _varint(b, i)
            yield f, t, v
        elif t == 2:
            n, i = _varint(b, i)
            yield f, t, (i, i + n)
            i += n
        elif t == 5:
            yield f, t, struct.unpack_from("<f", b, i)[0]
            i += 4
        elif t == 1:
            yield f, t, struct.unpack_from("<d", b, i)[0]
            i += 8
        else:
            raise ValueError(f"type protobuf {t}")


def _simplify(pts: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    """Douglas-Peucker itératif."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    t2 = tol * tol
    while stack:
        a, b = stack.pop()
        (ax, az), (bx, bz) = pts[a], pts[b]
        dx, dz = bx - ax, bz - az
        ll = dx * dx + dz * dz
        best, bi = t2, -1
        for i in range(a + 1, b):
            px, pz = pts[i]
            if ll:
                u = max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / ll))
                ex, ez = ax + u * dx - px, az + u * dz - pz
            else:
                ex, ez = px - ax, pz - az
            d = ex * ex + ez * ez
            if d > best:
                best, bi = d, i
        if bi >= 0:
            keep[bi] = True
            stack += [(a, bi), (bi, b)]
    return [p for p, k in zip(pts, keep) if k]


def parse_roads(b: bytes, tol: float = SIMPLIFY_M) -> list[dict]:
    """routes à sens unique (la voie de retour double la même route), simplifiées."""
    roads = []
    for f, t, (s, e) in ((f, t, v) for f, t, v in _fields(b) if t == 2):
        if f != 1:
            continue
        meta, pts = {}, []
        for f2, t2, v2 in _fields(b, s, e):
            if f2 == 1 and t2 == 2:
                meta = {k: v for k, tt, v in _fields(b, *v2) if tt == 0}
            elif f2 == 2 and t2 == 2:
                for f3, t3, (ps, pe) in ((a, c, d) for a, c, d in _fields(b, *v2) if c == 2):
                    if (pe - ps) % 40 == 0:
                        pts += [(x, z) for _d, x, _y, z, *_r in struct.iter_unpack("<10f", b[ps:pe])]
        if meta.get(3) or len(pts) < 2:
            continue
        line = _simplify(pts, tol)
        roads.append({"k": int(meta.get(2, 0)), "p": [round(c, 1) for xz in line for c in xz]})
    return roads


def parse_loop(b: bytes) -> list[list[float]]:
    """tracés « track_center_spline_fr_* » de ui_splines.scene, en [x, z, x, z…]."""
    out = []

    def points(s, e, acc):
        for f, t, v in _fields(b, s, e):
            if t != 2 or v[0] == v[1]:
                continue
            try:
                sub = list(_fields(b, *v))
            except (ValueError, IndexError, struct.error):
                continue
            if [(x[0], x[1]) for x in sub] == [(1, 5), (2, 5), (3, 5)]:
                if (sub[0][2], sub[1][2], sub[2][2]) != (1.0, 1.0, 1.0):   # échelle, pas un point
                    acc += [round(sub[0][2], 1), round(sub[2][2], 1)]
            else:
                points(*v, acc)

    for f, t, v in _fields(b):
        if f != 2 or t != 2:
            continue
        items = list(_fields(b, *v))
        name = next((bytes(b[x[2][0]:x[2][1]]).decode("ascii", "replace") for x in items if x[0] == 1 and x[1] == 2), "")
        if not name.startswith("track_center_spline"):
            continue
        acc: list[float] = []
        for x in items:
            if x[0] == 50 and x[1] == 2:
                points(*x[2], acc)
        if len(acc) >= 4:
            out.append(acc)
    return out


# --- construction et cache ----------------------------------------------------------------------

def build(path: Path) -> dict:
    entries = find_entries(path, {ROADS, LOOP})
    road_entry = next((v for k, v in entries.items() if k.lower() == ROADS.lower()), None)
    if road_entry is None:
        raise LookupError("pas de réseau routier Eifel dans ce paquet")
    roads = parse_roads(read_entry(path, road_entry))
    loop_entry = next((v for k, v in entries.items() if k.lower() == LOOP.lower()), None)
    loop = parse_loop(read_entry(path, loop_entry)) if loop_entry else []
    xs = [c for r in roads for c in r["p"][0::2]]
    zs = [c for r in roads for c in r["p"][1::2]]
    st = path.stat()
    return {"version": VERSION, "source": [st.st_size, int(st.st_mtime)],
            "bounds": [min(xs), min(zs), max(xs), max(zs)], "roads": roads, "loop": loop}


def _load_cache(path: Path) -> dict | None:
    try:
        with gzip.open(_cache_path(), "rt", encoding="utf-8") as f:
            data = json.load(f)
        st = path.stat()
        if data.get("version") == VERSION and data.get("source") == [st.st_size, int(st.st_mtime)]:
            return data
    except (OSError, ValueError):
        pass
    return None


def _run(path: Path) -> None:
    try:
        data = build(path)
        cache = _cache_path()
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        os.replace(tmp, cache)
        with _lock:
            _state.update(data=data, error=None)
        log.info("rp.basemap: %d routes Eifel lues dans %s", len(data["roads"]), path)
    except Exception as e:   # paquet absent, autre version du jeu : la carte reste sans fond
        log.warning("rp.basemap: fond de carte indisponible (%s)", e)
        with _lock:
            _state.update(error=str(e)[:200])
    finally:
        with _lock:
            _state["running"] = False


def get() -> tuple[dict | None, str]:
    """(fond, état) : « ok », « building » (lecture en cours, réessayer), « missing »."""
    path = _kspkg_path()
    with _lock:
        data = _state["data"]
        if data is not None:
            try:
                st = path.stat()
                if data["source"] == [st.st_size, int(st.st_mtime)]:
                    return data, "ok"
            except OSError:
                return data, "ok"
        if _state["running"]:
            return None, "building"
    if not path.is_file():
        return None, "missing"
    data = _load_cache(path)
    if data is not None:
        with _lock:
            _state.update(data=data, error=None)
        return data, "ok"
    with _lock:
        if _state["running"]:
            return None, "building"
        if _state["error"] and _state.get("failed_for") == [path.stat().st_size, int(path.stat().st_mtime)]:
            return None, "missing"
        _state.update(running=True, failed_for=[path.stat().st_size, int(path.stat().st_mtime)])
    threading.Thread(target=_run, args=(path,), name="rp-basemap", daemon=True).start()
    return None, "building"
