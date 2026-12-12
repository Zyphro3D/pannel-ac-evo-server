"""
Lecture lazy du content.kspkg : noms de voitures et presets.

Accès via get_car_name() et get_preset_class(). Le premier appel scanne
le fichier kspkg (~343 MB) et met en cache les résultats. Thread-safe.
"""

import glob
import logging
import mmap
import os
import re
import struct
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

_XOR_KEY     = struct.pack('<Q', 0x9F9721A97D1135C1)
_XOR_KEY_INT = struct.unpack('<Q', _XOR_KEY)[0]
_TABLE_START = 0x11700000

_lock = threading.Lock()
_car_names: dict[str, str] = {}      # car_slug → display name
_preset_names: dict[str, str] = {}   # preset_slug → car display name
_preset_classes: dict[str, str] = {} # preset_slug → class label
_loaded = False

# cars.json (voitures officielles + mods) : source principale des noms d'affichage.
# Le paquet content.kspkg du serveur actuel ne permet plus de retrouver les voitures
# par lecture de sa table (table éparpillée) : cars.json donne, pour chaque preset,
# « Nom de la voiture - Classe » (ex. « BMW M4 GT3 - Standard »).
_cars_json: dict[str, tuple[str, str]] = {}   # preset_slug → (nom voiture, classe)
_cars_json_loaded_at = 0.0   # horodatage du dernier chargement réussi ; rechargé toutes les 5 min (mods ajoutés)
_CARS_JSON_TTL = 300.0
_cars_json_warned = False

# Acronymes toujours en majuscules dans le fallback slug→nom
_ACRONYMS = {
    'amg', 'ap1', 'ae86', 'bop', 'csl', 'csr', 'cup',
    'exp', 'gr', 'gt', 'gt2', 'gt3', 'gt4', 'gta', 'gtm', 'gtr',
    'hf', 'lm', 'lms', 'mk1', 'mk8', 'mkiv', 'na', 'nd',
    'nsx', 'rs', 'sf', 'sto', 'zl1',
}


# ---------------------------------------------------------------------------
# Helpers binaires
# ---------------------------------------------------------------------------

def _xor(data: bytes) -> bytes:
    out = bytearray(len(data))
    view = memoryview(data)
    chunks = len(data) // 8
    for i in range(chunks):
        val = struct.unpack_from('<Q', view, i * 8)[0] ^ _XOR_KEY_INT
        struct.pack_into('<Q', out, i * 8, val)
    for j in range(chunks * 8, len(data)):
        out[j] = data[j] ^ _XOR_KEY[j % 8]
    return bytes(out)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    r = s = 0
    while pos < len(buf):
        b = buf[pos]; pos += 1
        r |= (b & 0x7F) << s
        if not (b & 0x80):
            break
        s += 7
    return r, pos


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def _extract_car_name(data: bytes) -> Optional[str]:
    """Retourne le premier nom d'affichage ASCII lisible trouvé dans le .car."""
    found = re.findall(rb'[A-Za-z][A-Za-z0-9 \-.()' + b"'" + rb'&]+', data)
    for raw in found[:8]:
        try:
            s = raw.decode('ascii').strip()
            if len(s) >= 5 and ' ' in s and s[0].isupper() and '\\' not in s:
                return s
        except Exception:
            pass
    return None


def _extract_preset_strings(data: bytes) -> list[str]:
    """Extrait les champs string lisibles du protobuf d'un .mechanicalcarpreset."""
    result: list[str] = []
    pos = 0
    while pos < len(data) - 2:
        try:
            tag, pos = _read_varint(data, pos)
        except Exception:
            break
        wire = tag & 7
        if wire == 0:
            _, pos = _read_varint(data, pos)
        elif wire == 2:
            try:
                length, pos = _read_varint(data, pos)
            except Exception:
                break
            if length <= 0 or length > len(data) - pos:
                break
            val = data[pos:pos + length]
            pos += length
            if 3 <= length <= 100:
                try:
                    s = val.decode('utf-8').strip()
                    if s and re.match(r'^[\w\s\-\.\(\)\'\|&:,°%/]+$', s):
                        result.append(s)
                except Exception:
                    pass
        elif wire == 5:
            pos += 4
        elif wire == 1:
            pos += 8
        else:
            break
        if len(result) >= 5:
            break
    return result


# ---------------------------------------------------------------------------
# Chargement
# ---------------------------------------------------------------------------

def _build_index(mm: mmap.mmap) -> dict[str, dict]:
    index: dict[str, dict] = {}
    off = _TABLE_START
    empty = 0
    while off + 0x100 <= mm.size() and empty < 512:
        raw = mm[off:off + 0x100]
        dec = _xor(raw)
        raw_path = dec[0:0xE0].split(b'\x00')[0]
        if not raw_path:
            empty += 1
            off += 0x100
            continue
        empty = 0
        try:
            path = raw_path.decode('utf-8').replace('\\', '/')
            if not all(32 <= ord(c) < 128 for c in path):
                off += 0x100
                continue
        except Exception:
            off += 0x100
            continue
        flags     = struct.unpack_from('<H', dec, 0xE4)[0]
        file_size = struct.unpack_from('<Q', dec, 0xF0)[0]
        file_off  = struct.unpack_from('<Q', dec, 0xF8)[0]
        if not (flags & 0x01):
            index[path] = {
                'size':   file_size,
                'offset': file_off,
                'xor':    bool(flags & 0x100),
            }
        off += 0x100
    return index


def _read_entry(mm: mmap.mmap, entry: dict) -> bytes:
    raw = mm[entry['offset']:entry['offset'] + entry['size']]
    return _xor(raw) if entry['xor'] else raw


def _load() -> None:
    global _car_names, _preset_names, _preset_classes, _loaded
    kspkg_path = os.environ.get('KSPKG_PATH', '/aceserver/content.kspkg')
    if not os.path.exists(kspkg_path):
        logger.warning('kspkg_reader: %s introuvable, les noms de voitures seront générés depuis le slug', kspkg_path)
        _loaded = True
        return

    logger.info('kspkg_reader: chargement de %s', kspkg_path)
    fh = open(kspkg_path, 'rb')
    mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
    try:
        index = _build_index(mm)

        # --- Noms de voitures ---
        car_files = [p for p in index if p.endswith('.car') and '/data/' in p]
        names: dict[str, str] = {}
        for path in car_files:
            slug = path.split('/')[2]
            if slug == 'dummycar':
                continue
            data = _read_entry(mm, index[path])
            name = _extract_car_name(data)
            if name:
                names[slug] = name
        _car_names = names

        # --- Presets ---
        p_names: dict[str, str] = {}
        p_classes: dict[str, str] = {}
        preset_files = [p for p in index if p.endswith('.mechanicalcarpreset')]
        for path in preset_files:
            preset_slug = path.rsplit('/', 1)[-1].replace('.mechanicalcarpreset', '')
            car_slug    = path.split('/')[2]
            car_name    = names.get(car_slug) or slug_to_name(car_slug)
            data        = _read_entry(mm, index[path])
            strs        = _extract_preset_strings(data)
            p_names[preset_slug]   = car_name
            p_classes[preset_slug] = strs[2] if len(strs) >= 3 else ''
        _preset_names   = p_names
        _preset_classes = p_classes

        logger.info('kspkg_reader: %d voitures, %d presets chargés', len(names), len(p_names))
    finally:
        mm.close()
        fh.close()
    _loaded = True


def _ensure_loaded() -> None:
    global _loaded
    if not _loaded:
        with _lock:
            if not _loaded:
                _load()


# Presets lus en cherchant les entrées de table dans tout le paquet (0.3 s) : leur place change à chaque version du jeu.
_preset_index: dict[str, tuple] = {}   # chemin du paquet → ((date, taille), {preset: (entrée visualcarpreset, entrée carfinalstate)})


def _index_presets(mm: mmap.mmap) -> dict[str, tuple[dict, dict]]:
    mechs: dict[str, list[str]] = {}       # dossier → presets mécaniques
    visuals: dict[str, dict] = {}
    states: dict[str, dict] = {}
    for start in (b'content\\', b'content/'):
        pattern = _xor(start)
        off = mm.find(pattern)
        while off >= 0:
            if off % 0x100 == 0 and off + 0x100 <= mm.size():
                dec = _xor(mm[off:off + 0x100])
                path = dec[0:0xE0].split(b'\x00')[0].decode('latin-1').replace('\\', '/').lower()
                folder, _, name = path.rpartition('/')
                flags, = struct.unpack_from('<H', dec, 0xE4)
                size, pos = struct.unpack_from('<QQ', dec, 0xF0)
                if not flags & 0x01 and pos + size <= mm.size():
                    entry = {'size': size, 'offset': pos, 'xor': bool(flags & 0x100), 'folder': folder}
                    if name.endswith('.mechanicalcarpreset'):
                        mechs.setdefault(folder, []).append(name[:-len('.mechanicalcarpreset')])
                    elif name.endswith('.visualcarpreset'):
                        visuals[path[:-len('.visualcarpreset')]] = entry
                    elif name.endswith('.carfinalstate'):
                        states[path[:-len('.carfinalstate')]] = entry
            off = mm.find(pattern, off + 1)
    out: dict[str, tuple[dict, dict]] = {}
    for path, state in sorted(states.items()):     # nom : <voiture>_<preset mécanique>_<preset visuel>
        folder, _, name = path.rpartition('/')
        for mech in mechs.get(folder, []):
            _, found, visual = name.partition(f'_{mech}_')
            if found and f'{folder}/{visual}' in visuals:
                out.setdefault(mech, (visuals[f'{folder}/{visual}'], state))
    return out


def find_preset(names: list[str], server_id: int = 1) -> Optional[tuple[str, bytes, bytes]]:
    """(preset, contenu du .visualcarpreset, contenu du .carfinalstate) du premier preset de `names` présent dans le
    paquet du jeu, sinon dans un mod de ce serveur ; None si aucun."""
    main = os.environ.get('KSPKG_PATH', '/aceserver/content.kspkg')
    root = os.path.dirname(main)
    mods = os.path.join(root, 'mods-server', str(int(server_id)))   # rempli par mod_assign ; absent = dossier commun
    if not os.path.isdir(mods):
        mods = os.path.join(root, 'mods')
    for path in [main, *sorted(glob.glob(os.path.join(mods, '*.kspkg')))]:
        try:
            with open(path, 'rb') as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                st = os.fstat(fh.fileno())
                sig = (st.st_mtime_ns, st.st_size)
                with _lock:
                    cached = _preset_index.get(path)
                    if cached is None or cached[0] != sig:
                        cached = _preset_index[path] = (sig, _index_presets(mm))
                for name in names:
                    if name.lower() in cached[1]:
                        visual, state = cached[1][name.lower()]
                        return name, _read_entry(mm, visual), _read_entry(mm, state)
        except (OSError, ValueError) as exc:   # absent, vide, ou en cours de mise à jour
            logger.warning('kspkg_reader: %s illisible (%s)', path, exc)
    return None


# ---------------------------------------------------------------------------
# API publique
# ---------------------------------------------------------------------------

def slug_to_name(slug: str) -> str:
    """Transforme un slug en nom lisible (fallback quand l'extraction échoue)."""
    name = slug.replace('ks_', '').replace('_', ' ')
    return ' '.join(
        w.upper() if w in _ACRONYMS else w.capitalize()
        for w in name.split()
    )


def _split_display_name(display: str) -> tuple[str, str]:
    """« BMW M4 GT3 - Standard » → ('BMW M4 GT3', 'Standard'). Sans séparateur : (nom, '')."""
    if ' - ' in display:
        name, cls = display.rsplit(' - ', 1)
        return name.strip(), cls.strip()
    return display.strip(), ''


def _ensure_cars_json() -> None:
    global _cars_json, _cars_json_loaded_at, _cars_json_warned
    now = time.monotonic()
    if _cars_json and now - _cars_json_loaded_at < _CARS_JSON_TTL:
        return
    with _lock:
        if _cars_json and now - _cars_json_loaded_at < _CARS_JSON_TTL:
            return
        table: dict[str, tuple[str, str]] = {}
        try:
            # Import local : server_config importe déjà une partie de l'application.
            from app.services.server_config import load_cars
            for car in load_cars():
                slug = car.get('name', '')
                display = car.get('display_name', '')
                if slug and display:
                    table[slug] = _split_display_name(display)
        except Exception as exc:  # cars.json absent ou illisible : on retombe sur le paquet
            if not _cars_json_warned:   # un seul avertissement (get_car_name est appelé en boucle)
                logger.warning('kspkg_reader: cars.json illisible (%s), repli sur content.kspkg', exc)
                _cars_json_warned = True
        if table:                       # table vide = cars.json absent : on réessaiera au prochain appel
            _cars_json = table
            _cars_json_loaded_at = now


def get_car_name(slug: str) -> str:
    """
    Retourne le nom d'affichage pour un slug voiture ou preset.

    Essaie d'abord cars.json (preset_slug), puis la table des presets lue dans
    content.kspkg, puis celle des voitures (car_slug), puis le fallback slug→nom.
    """
    _ensure_cars_json()
    if slug in _cars_json:
        return _cars_json[slug][0]
    _ensure_loaded()
    return (
        _preset_names.get(slug)
        or _car_names.get(slug)
        or slug_to_name(slug)
    )


def get_preset_class(slug: str) -> str:
    """
    Retourne le label de classe pour un preset slug.

    Exemples : 'Standard', 'GT3', 'BOP Carrera Cup', ''
    """
    _ensure_cars_json()
    if slug in _cars_json and _cars_json[slug][1]:
        return _cars_json[slug][1]
    _ensure_loaded()
    return _preset_classes.get(slug, '')
