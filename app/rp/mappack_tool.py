#!/usr/bin/env python3
"""Fabrique le pack de carte Eifel d'EvoPanel à partir du jeu installé (AC EVO 0.10, content.kspkg du CLIENT).

Le paquet du serveur dédié ne contient que le trafic : le fond, les villages et les lieux ne sont que dans le
jeu complet. Cet outil se lance sur le PC qui a le jeu, lit le paquet sans rien y écrire, et produit un zip à
déposer dans le panel (RP › Carte › Fond de carte). Aucune donnée du jeu n'est dans le dépôt du panel.
Le panel ne l'importe pas : il le sert tel quel en téléchargement (mappack_eifel.py), d'où l'absence de dépendance au panel.

    python mappack_eifel.py "C:\\...\\Assetto Corsa EVO\\content.kspkg" [-o eifel-mappack.zip] [--niveau 3]

Dépendance : Pillow (pip install pillow). Le zip contient :
- fond.jpg : la carte que le jeu a rendue (content/tracks/eifel/generated/chart, tuiles background + roads),
  recadrée sur le réseau routier ± 1 km. Tuile du niveau N = 512·2^N m sur 1024 px ; la tuile (x, y) couvre le
  monde [x·T, (x+1)·T] en x et en z, sans rotation (niveau 3 = 4 m/px).
- pack.json : calage de l'image (x0, z0, m par px), villages, lieux (area_1_poi.scene), tracé de la Nordschleife
  (ui_splines.scene). Repère : x, z du jeu, celui des positions de ZCoach.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import struct
import sys
import zipfile
from pathlib import Path

from PIL import Image

XOR_KEY = 0x9F9721A97D1135C1
TABLE_SIZES = (0x4_000_000, 0x2_000_000)
ENTRY = 0x100
CHART = "content/tracks/eifel/generated/chart/"
POI = "content/tracks/eifel/containers/gameplay_content/area_1/area_1_poi/area_1_poi.scene"
SPLINES = "content/tracks/eifel/containers/ui_splines.scene"
FORMATS = {13: (1, 0.5), 17: (3, 1.0), 34: (7, 1.0)}   # format de texture -> (BCn, octets par pixel)
KINDS = {1: "meet", 7: "landmark", 9: "hotel", 10: "restaurant", 11: "statue"}
MARGIN_M = 1000


def xor(b: bytes) -> bytes:
    k = struct.pack("<Q", XOR_KEY)
    n = len(b) // 8 * 8
    out = bytearray(len(b))
    for i in range(0, n, 8):
        struct.pack_into("<Q", out, i, struct.unpack_from("<Q", b, i)[0] ^ XOR_KEY)
    for j in range(n, len(b)):
        out[j] = b[j] ^ k[j % 8]
    return bytes(out)


class Package:
    """table des fichiers (fin du paquet) et lecture d'un fichier, sans rien écrire."""

    def __init__(self, path: Path):
        self.f = open(path, "rb")
        size = path.stat().st_size
        self.files: dict[str, tuple[int, int, bool]] = {}
        for ts in TABLE_SIZES:
            if ts > size:
                continue
            self.f.seek(size - ts)
            first = xor(self.f.read(ENTRY))
            if first[:0xE0].split(b"\0")[0].lower().startswith(b"content\\"):
                self.f.seek(size - ts)
                table = xor(self.f.read(ts))
                break
        else:
            raise SystemExit("table des fichiers introuvable : est-ce bien le content.kspkg du jeu ?")
        for i in range(0, len(table), ENTRY):
            e = table[i:i + ENTRY]
            name = e[:0xE0].split(b"\0")[0]
            if not name:
                break
            flags = struct.unpack_from("<H", e, 0xE4)[0]
            if flags & 1:
                continue
            fsize, off = struct.unpack_from("<QQ", e, 0xF0)
            self.files[name.decode("utf-8", "replace").replace("\\", "/").lower()] = (fsize, off, bool(flags & 0x100))

    def read(self, name: str) -> bytes:
        fsize, off, xored = self.files[name]
        self.f.seek(off)
        b = self.f.read(fsize)
        return xor(b) if xored else b


# --- protobuf brut ----------------------------------------------------------------------------

def varint(b: bytes, i: int) -> tuple[int, int]:
    r = s = 0
    while True:
        c = b[i]; i += 1; r |= (c & 0x7F) << s; s += 7
        if c < 0x80:
            return r, i


def parse(b: bytes) -> list[tuple[int, int, object]]:
    i, out = 0, []
    while i < len(b):
        k, i = varint(b, i)
        f, t = k >> 3, k & 7
        if t == 0:
            v, i = varint(b, i)
        elif t == 1:
            v = struct.unpack_from("<d", b, i)[0]; i += 8
        elif t == 5:
            v = struct.unpack_from("<f", b, i)[0]; i += 4
        elif t == 2:
            n, i = varint(b, i); v = b[i:i + n]; i += n
            if i > len(b):
                raise ValueError("longueur")
        else:
            raise ValueError("type %d" % t)
        out.append((f, t, v))
    return out


def sub(b: bytes, *path: int):
    for p in path:
        b = next((v for f, t, v in parse(b) if f == p and t == 2), None)
        if b is None:
            return None
    return b


def fields(b: bytes) -> dict:
    return {f: v for f, t, v in parse(b)}


# --- contenu ----------------------------------------------------------------------------------

def read_places(b: bytes) -> tuple[list[dict], list[dict]]:
    """(villages, lieux) d'area_1_poi.scene. Fiche = champ 50.112.1000.2.127 : 3 nom, 14 type (23 = village,
    32 = 2 bourg / 1 village) ; sans type : stations et garages, d'après le nom interne."""
    labels, poi = [], []
    for f, t, e in parse(b):
        if f != 2 or t != 2:
            continue
        card = sub(e, 50, 112, 1000, 2, 127)
        pos = sub(e, 4, 1)
        if card is None or pos is None:
            continue
        c, p, ent = fields(card), fields(pos), fields(e)
        if 3 not in c or not isinstance(c[3], bytes):
            continue
        name = c[3].decode("utf-8", "replace").strip()
        x, z = round(float(p.get(1, 0.0)), 1), round(float(p.get(3, 0.0)), 1)
        if c.get(14) == 23:
            labels.append(dict(name=name, kind=2 if c.get(32) == 2 else 1, x=x, z=z))
            continue
        kind = KINDS.get(c.get(14))
        if kind is None:
            iid = ent.get(1, b"").decode("utf-8", "replace") if isinstance(ent.get(1), bytes) else ""
            kind = "gas" if iid.startswith("poi_gas") else "garage" if iid.startswith("poi_garage") else None
        if kind:
            poi.append(dict(name=name, kind=kind, x=x, z=z))
    return labels, poi


def read_loop(b: bytes) -> list[list[float]]:
    """tracés « track_center_spline_fr_* » : [x, z, x, z…] ; point = message {1: x, 2: y, 3: z} en float32."""
    out = []

    def walk(m: bytes, acc: list):
        try:
            items = parse(m)
        except (ValueError, IndexError, struct.error):
            return
        if [(f, t) for f, t, _ in items] == [(1, 5), (2, 5), (3, 5)]:
            if (items[0][2], items[1][2], items[2][2]) != (1.0, 1.0, 1.0):   # échelle, pas un point
                acc += [round(items[0][2], 1), round(items[2][2], 1)]
            return
        for f, t, v in items:
            if t == 2 and v:
                walk(v, acc)

    for f, t, e in parse(b):
        if f != 2 or t != 2:
            continue
        ent = fields(e)
        if not (isinstance(ent.get(1), bytes) and ent[1].startswith(b"track_center_spline")):
            continue
        acc: list[float] = []
        for ff, tt, v in parse(e):
            if ff == 50 and tt == 2:
                walk(v, acc)
        if len(acc) >= 4:
            out.append(acc)
    return out


def decode_texture(pkg: Package, base: str) -> Image.Image:
    """mip 0 d'une texture du jeu (en-tête .texture, données .texturemips en tuiles)."""
    h = fields(pkg.read(base + ".texture"))
    W, H, fmt = h[1], h[2], h[4]
    tiling = fields(h[12])
    TW, TH = tiling[1], tiling[2]
    bcn, bpp = FORMATS[fmt]
    data = pkg.read(base + ".texturemips")
    size = int(TW * TH * bpp)
    tx, ty = -(-W // TW), -(-H // TH)
    im = Image.new("RGBA", (tx * TW, ty * TH))
    for j in range(ty):
        for i in range(tx):
            k = j * tx + i
            im.paste(Image.frombytes("RGBA", (TW, TH), data[k * size:(k + 1) * size], "bcn", bcn), (i * TW, j * TH))
    return im.crop((0, 0, W, H))


def build(pkg: Package, level: int) -> tuple[bytes, dict]:
    tiles = {}
    for name in pkg.files:
        m = re.match(re.escape(CHART) + r"(background|roads)_(\d+)_(-?\d+)_(-?\d+)\.texture$", name)
        if m:
            tiles.setdefault((m[1], int(m[2])), []).append((int(m[3]), int(m[4])))
    zero = tiles.get(("roads", 0))
    if not zero or ("background", level) not in tiles:
        raise SystemExit("carte Eifel introuvable dans ce paquet (version du jeu ?)")
    # emprise : tuiles de routes du niveau 0 (512 m), ± 1 km
    x0 = min(x for x, _ in zero) * 512 - MARGIN_M
    x1 = (max(x for x, _ in zero) + 1) * 512 + MARGIN_M
    z0 = min(y for _, y in zero) * 512 - MARGIN_M
    z1 = (max(y for _, y in zero) + 1) * 512 + MARGIN_M
    T = 512 * 2 ** level
    mpp = T / 1024
    W, H = int((x1 - x0) / mpp), int((z1 - z0) / mpp)
    img = Image.new("RGBA", (W, H), (24, 56, 41, 255))
    for layer in ("background", "roads"):
        for tx, ty in tiles.get((layer, level), []):
            px, py = round((tx * T - x0) / mpp), round((ty * T - z0) / mpp)
            if px >= W or py >= H or px + 1024 <= 0 or py + 1024 <= 0:
                continue
            t = decode_texture(pkg, f"{CHART}{layer}_{level}_{tx}_{ty}")
            if layer == "background":
                img.paste(t, (px, py))
            else:
                over = Image.new("RGBA", t.size, (0, 0, 0, 0))
                over.paste(img.crop((px, py, px + t.width, py + t.height)), (0, 0))
                over.alpha_composite(t)
                img.paste(over, (px, py))
        print(f"  {layer} niveau {level} : {len(tiles.get((layer, level), []))} tuiles", file=sys.stderr)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85, optimize=True)
    labels, poi = read_places(pkg.read(POI)) if POI in pkg.files else ([], [])
    loop = read_loop(pkg.read(SPLINES)) if SPLINES in pkg.files else []
    meta = {"format": "evopanel-mappack", "version": 1, "map": "eifel",
            "image": {"file": "fond.jpg", "x0": x0, "z0": z0, "m_per_px": mpp, "width": W, "height": H},
            "labels": labels, "poi": poi, "loop": loop}
    return buf.getvalue(), meta


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("kspkg", type=Path, help="content.kspkg du jeu (dossier d'installation d'Assetto Corsa EVO)")
    ap.add_argument("-o", "--out", default="eifel-mappack.zip", help="zip à produire ; « - » : sortie standard")
    ap.add_argument("--niveau", type=int, default=3, choices=range(2, 6), help="détail : 3 = 4 m/px (défaut), 4 = 8 m/px")
    a = ap.parse_args()
    if not a.kspkg.is_file():
        raise SystemExit(f"fichier introuvable : {a.kspkg}")
    pkg = Package(a.kspkg)
    jpg, meta = build(pkg, a.niveau)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("pack.json", json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
        z.writestr("fond.jpg", jpg, compress_type=zipfile.ZIP_STORED)
    if a.out == "-":
        sys.stdout.buffer.write(buf.getvalue())
    else:
        Path(a.out).write_bytes(buf.getvalue())
    print(f"{a.out} : {meta['image']['width']}×{meta['image']['height']} px, {len(meta['labels'])} villages, "
          f"{len(meta['poi'])} lieux, {len(meta['loop'])} tracés", file=sys.stderr)


if __name__ == "__main__":
    main()
