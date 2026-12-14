"""Options de lancement du serveur de jeu (« Extra parameters » du lanceur Kunos 0.10).

Rangées dans la config comme le lanceur : Server.ExtraParameters, texte « -nom=valeur -nom2 ».
Seules les options du catalogue server_options.json (à côté de ce module) (tiré de `-helpfull` du serveur)
passent, avec une valeur du bon type : c'est une frontière de confiance (le texte finit sur la
ligne de commande du serveur), tout le reste est écarté.
"""
import json
import re
from functools import lru_cache
from pathlib import Path

_CATALOG = Path(__file__).resolve().parent / "server_options.json"
_TOKEN = re.compile(r"^-([a-z0-9_]{1,64})(?:=(.*))?$")
_TEXT = re.compile(r"^[A-Za-z0-9_.,:/\\-]{1,200}$")
_INT = re.compile(r"^-?\d{1,10}$")
_FLOAT = re.compile(r"^-?\d{1,10}(?:\.\d{1,6})?$")
_TRUE, _FALSE = ("true", "1", "yes", "on"), ("false", "0", "no", "off")

# Options qui doublent une case du panel. Le serveur reçoit « -serverconfig <json> » PUIS ces
# options : posées sur la ligne de commande, elles écrasaient en silence le réglage de la config de
# course, sans que rien ne le montre dans le panel (deux chemins pour un même paramètre, relevé de
# la phase 2). Principe tranché le 14/12/2026 : **le json fait foi**, et « les options » ne propose
# plus ce qui a une case. Elles ne sont ni affichées, ni acceptées, ni envoyées au serveur ; une
# config qui en portait encore est nettoyée à son prochain enregistrement.
SHADOWED = {
    "mandatory_pitstop_start_ms":  "Config de course → Course → Arrêt obligatoire (fenêtre)",
    "mandatory_pitstop_end_ms":    "Config de course → Course → Arrêt obligatoire (fenêtre)",
    "mandatory_pitstop_refuel":    "Config de course → Course → Arrêt obligatoire (ravitaillement)",
    "mandatory_pitstop_tyrechange": "Config de course → Course → Arrêt obligatoire (pneus)",
    "dynamic_weather":             "Config de course → Météo (comportement)",
    "never_ending_sessions":       "Config de course → Durée des séances",
}


@lru_cache(maxsize=1)
def catalog() -> dict:
    """{"groups": [...], "options": [...]} ; vide si le fichier manque (rien ne passe alors).
    Sans les options qui doublent une case du panel (SHADOWED)."""
    try:
        data = json.loads(_CATALOG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"groups": [], "options": []}
    data["options"] = [o for o in data.get("options", []) if o.get("name") not in SHADOWED]
    return data


def _by_name() -> dict:
    return {o["name"]: o for o in catalog().get("options", [])}


def _clean_value(opt: dict, raw: str | None) -> str | None:
    """Valeur normalisée, ou None si elle ne convient pas au type de l'option."""
    t = opt["type"]
    if t == "bool":
        v = "true" if raw is None else raw.strip().lower()
        return "true" if v in _TRUE else "false" if v in _FALSE else None
    if raw is None:
        return None
    raw = raw.strip()
    if t in ("int32", "int64", "uint32", "uint64"):
        if not _INT.match(raw):
            return None
        n = int(raw)
    elif t == "double":
        if not _FLOAT.match(raw):
            return None
        n = float(raw)
    else:
        return raw if _TEXT.match(raw) else None
    if "min" in opt and not (opt["min"] <= n <= opt["max"]):
        return None
    return raw


def parse(text: str | None) -> dict:
    """{nom: valeur normalisée} des options valides de `text` ; le reste est ignoré."""
    known, out = _by_name(), {}
    for tok in (text or "").split():
        m = _TOKEN.match(tok)
        opt = known.get(m.group(1)) if m else None
        if opt is None:
            continue
        val = _clean_value(opt, m.group(2))
        if val is not None:
            out[opt["name"]] = val
    return out


def serialize(values: dict) -> str:
    """Texte au format du lanceur, options oui/non écrites seulement si elles quittent leur défaut."""
    known, parts = _by_name(), []
    for name, val in values.items():
        opt = known.get(name)
        if opt is None:
            continue
        if opt["type"] == "bool":
            if val == opt["default"]:
                continue
            parts.append(f"-{name}" if val == "true" else f"-{name}=false")
        else:
            parts.append(f"-{name}={val}")
    return " ".join(parts)


def normalize(text: str | None) -> str:
    return serialize(parse(text))


def flags(config: dict | None) -> list[str]:
    """Arguments à ajouter au lancement pour cette config (liste vide si rien de valide)."""
    server = (config or {}).get("Server") or {}
    text = normalize(server.get("ExtraParameters") if isinstance(server, dict) else "")
    return text.split() if text else []
