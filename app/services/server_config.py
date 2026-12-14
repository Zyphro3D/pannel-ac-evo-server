import json
import logging
import os
import re
import shutil
from pathlib import Path
from flask import current_app, session

from app.services.i18n import _

log = logging.getLogger(__name__)


class ConfigJsonError(Exception):
    """Raised when the active config file contains invalid JSON."""
    def __init__(self, filename: str, line: int, col: int, msg: str):
        self.filename = filename
        self.line     = line
        self.col      = col
        super().__init__(f"{filename}: line {line} col {col} — {msg}")


def _configs_base() -> Path:
    """Dossier partagé des configs (source de vérité). Fonctionne avec ou sans app context."""
    try:
        return Path(current_app.config["CONFIGS_DIR"])
    except RuntimeError:
        return Path(os.environ.get("CONFIGS_DIR", "/aceserver/configs"))


def _results_post_url(server_id: int) -> str:
    """URL du webhook d'ingestion de résultats, avec le server_id pour que le
    panel sache quel serveur a envoyé le résultat (cf. api.py:results_ingest)."""
    import os as _os
    port       = _os.environ.get("PANEL_PORT", "4300")
    deploy     = _os.environ.get("DEPLOY_MODE", "native")
    panel_host = "panel" if deploy == "docker_split" else "127.0.0.1"
    from app.services.netutil import ingest_token
    return f"http://{panel_host}:{port}/api/results/ingest?server_id={server_id}&sig={ingest_token(server_id)}"


def deploy_config(config_name: str, server_id: int) -> None:
    """Copie config_name depuis la bibliothèque partagée vers server-{id}/,
    en injectant TcpPort/UdpPort/HttpPort/ResultsPostUrl propres à ce serveur.

    Relit la source depuis le disque plutôt que de réutiliser un dict déjà en
    mémoire (appelant potentiellement différent) — doit donc réappliquer
    inject_server_settings() elle-même. Sans ça, le fichier déployé (celui
    que lit le bot pour s'élever admin) ne recevait jamais SERVER_ADMIN_PASSWORD
    ni les autres réglages globaux, même si les arguments de lancement du jeu
    (construits séparément depuis le dict déjà injecté) l'avaient bien."""
    if not _valid_config_name(config_name):
        log.warning("deploy_config: nom de config invalide refusé : %r", config_name)
        return
    base = _configs_base()
    src  = base / config_name
    if not src.exists():
        log.warning("deploy_config: source introuvable : %s", config_name)
        return
    runtime = base / f"server-{server_id}"
    runtime.mkdir(parents=True, exist_ok=True)
    dst  = runtime / config_name
    data = json.loads(src.read_text(encoding="utf-8"))
    inject_server_settings(data, server_id=server_id)
    data.setdefault("Server", {})["ResultsPostUrl"] = _results_post_url(server_id)
    try:
        from app.models import Server
        from app.services.database import db
        srv = db.session.get(Server, server_id)
        if srv:
            data["Server"].update({
                "TcpPort":  srv.tcp_port,
                "UdpPort":  srv.udp_port,
                "HttpPort": srv.http_port,
            })
    except Exception as e:
        log.warning("deploy_config: DB lookup échouée pour server %d: %s", server_id, e)
    _atomic_write_json(dst, data)
    log.info("deploy_config: %s → server-%d/", config_name, server_id)


def deployed_configs(server_id: int) -> set[str]:
    """Noms des configs déjà déployées pour ce serveur (présentes dans server-{id}/)."""
    d = _configs_base() / f"server-{server_id}"
    if not d.exists():
        return set()
    return {f.name for f in d.glob("*.json") if f.is_file()}


def delete_server_runtime_dir(server_id: int) -> None:
    """Supprime server-{id}/ lors de la suppression d'un serveur."""
    d = _configs_base() / f"server-{server_id}"
    if d.exists():
        shutil.rmtree(str(d))
        log.info("delete_server_runtime_dir: server-%d/ supprimé", server_id)


def _atomic_write_json(path: Path, data: dict):
    """Write JSON atomically (tmp file + os.replace) to avoid partial reads on crash."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _current_server_id() -> int:
    return int(session.get("current_server_id", 1) or 1)


# ── Helpers dossier ──────────────────────────────────────────────────────────

def _configs_dir() -> Path:
    return _configs_base()

def _cars_path() -> Path:
    return Path(current_app.config["CARS_JSON_PATH"])

def _events_path(mode: str = "practice") -> Path:
    key = {"practice": "EVENTS_PRACTICE_JSON_PATH",
           "freeroam": "EVENTS_FREEROAM_JSON_PATH"}.get(mode, "EVENTS_RACE_JSON_PATH")
    return Path(current_app.config[key])

def _mods_dir() -> Path:
    return Path(current_app.config["MODS_DIR"])


# ── Validation du nom de fichier de config ────────────────────────────────────

_CONFIG_NAME_RE = re.compile(r'^[\w\-. ]+\.json$')

def _valid_config_name(name: str) -> bool:
    """Valide qu'un nom de config est sûr : alphanum/tiret/espace/point, extension .json."""
    return bool(_CONFIG_NAME_RE.match(name)) and ".." not in name and "/" not in name and "\\" not in name


# ── Gestion des fichiers de config ───────────────────────────────────────────

def list_configs() -> list[str]:
    """Retourne les noms de tous les fichiers .json dans CONFIGS_DIR."""
    d = _configs_dir()
    return sorted(p.name for p in d.glob("*.json") if p.is_file())


def get_active_config_name(server_id: int | None = None) -> str:
    """Config active stockée en DB par serveur ; fallback sur le premier fichier trouvé.
    Sans ``server_id`` : le serveur choisi dans la session."""
    from app.models import Server
    from app.services.database import db
    configs = list_configs()
    if not configs:
        return ""
    sid = server_id or _current_server_id()
    srv = db.session.get(Server, sid)
    name = srv.active_config if srv else None
    if name and name in configs:
        return name
    if srv:
        srv.active_config = configs[0]
        db.session.commit()
    return configs[0]


def set_active_config(name: str) -> bool:
    from app.models import Server
    from app.services.database import db
    configs = list_configs()
    if name not in configs:
        return False
    sid = _current_server_id()
    srv = db.session.get(Server, sid)
    if srv:
        srv.active_config = name
        db.session.commit()
    return True


def _active_path() -> Path:
    return _configs_dir() / get_active_config_name()


def create_config(name: str, copy_from: str | None = None) -> dict:
    """Crée un nouveau fichier de config. Copie copy_from si fourni, sinon template vide."""
    if not name.endswith(".json"):
        name += ".json"
    if not _valid_config_name(name):
        return {"ok": False, "error": "invalid_name"}

    dest = _configs_dir() / name
    if dest.exists():
        return {"ok": False, "error": "file_exists"}

    if copy_from:
        if not _valid_config_name(copy_from):
            return {"ok": False, "error": "invalid_source_name"}
        src = _configs_dir() / copy_from
        if not src.exists():
            return {"ok": False, "error": "source_not_found"}
        shutil.copy2(src, dest)
    else:
        dest.write_text(json.dumps(_default_config(), indent=2, ensure_ascii=False), encoding="utf-8")

    return {"ok": True, "name": name}


def delete_config(name: str) -> dict:
    configs = list_configs()
    if name not in configs:
        return {"ok": False, "error": "not_found"}
    if len(configs) == 1:
        return {"ok": False, "error": "cannot_delete_last"}

    (_configs_dir() / name).unlink()

    from app.models import Server
    from app.services.database import db
    remaining = [c for c in configs if c != name]
    for srv in Server.query.filter_by(active_config=name).all():
        srv.active_config = remaining[0]
    db.session.commit()
    _replace_in_rotations(name, None)

    return {"ok": True}


def rename_config(old_name: str, new_name: str) -> dict:
    if not new_name.endswith(".json"):
        new_name += ".json"
    if not _valid_config_name(new_name):
        return {"ok": False, "error": "invalid_name"}
    configs = list_configs()
    if old_name not in configs:
        return {"ok": False, "error": "not_found"}
    if new_name in configs:
        return {"ok": False, "error": "file_exists"}
    (_configs_dir() / old_name).rename(_configs_dir() / new_name)

    from app.models import Server
    from app.services.database import db
    for srv in Server.query.filter_by(active_config=old_name).all():
        srv.active_config = new_name
    db.session.commit()
    _replace_in_rotations(old_name, new_name)

    # Serveurs lancés sur cette config : leur état et leur copie déployée portent l'ancien nom
    from app.services.process_manager import rename_config_in_state
    for (sid,) in db.session.query(Server.id).all():
        copy = _configs_base() / f"server-{sid}" / old_name
        if copy.exists():
            copy.replace(copy.with_name(new_name))
        rename_config_in_state(old_name, new_name, sid)

    return {"ok": True, "name": new_name}


def _replace_in_rotations(old_name: str, new_name: str | None) -> None:
    """Config renommée ou supprimée (None) : la file de roulement de chaque serveur suit."""
    from app.models import Server
    from app.services.database import db
    from app.services.rotation_manager import get_rotation, save_rotation
    for (sid,) in db.session.query(Server.id).all():
        rot = get_rotation(sid)
        if old_name in rot["configs"]:
            rot["configs"] = [new_name if c == old_name else c for c in rot["configs"] if new_name or c != old_name]
            save_rotation(rot, sid)


# ── Réparation de la config ──────────────────────────────────────────────────

def _deep_merge(base: dict, override: dict) -> dict:
    """Fusionne override dans base : les clés manquantes sont ajoutées depuis base."""
    result = base.copy()
    for key, val in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(val, dict):
            result[key] = _deep_merge(result[key], val)
        else:
            result[key] = val
    return result


def check_config() -> list[str]:
    """Retourne la liste des problèmes détectés dans la config active."""
    issues = []
    try:
        with open(_active_path(), "r", encoding="utf-8") as f:
            config = json.load(f)
    except Exception as e:
        return [f"Fichier illisible : {e}"]

    default = _default_config()
    for section in ("Server", "Event", "Sessions"):
        if section not in config:
            issues.append(f"Section manquante : {section}")
            continue
        for key in default[section]:
            if key not in config[section]:
                issues.append(f"{section}.{key} manquant")

    for sess_key in ("PracticeSession", "QualifyingSession", "WarmupSession", "RaceSession"):
        if "Sessions" in config and sess_key not in config.get("Sessions", {}):
            issues.append(f"Session manquante : {sess_key}")

    return issues


def repair_config() -> dict:
    """Répare la config active en fusionnant avec les valeurs par défaut."""
    try:
        config = load_config()
    except Exception:
        config = {}
    repaired = _deep_merge(_default_config(), config)
    save_config(repaired)
    issues_after = check_config()
    return {"ok": True, "remaining_issues": issues_after}


# ── Lecture / écriture de la config active ───────────────────────────────────

def load_config() -> dict:
    path = _active_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except json.JSONDecodeError as e:
        raise ConfigJsonError(path.name, e.lineno, e.colno, e.msg) from e
    return _deep_merge(_default_config(), _strip_global_secrets(raw))


def _strip_global_secrets(raw: dict) -> dict:
    """Retire des configs partagées les mots de passe globaux (page Paramètres, superadmin) que
    les anciennes versions y recopiaient : l'API de config les servait à tout admin.
    AdminPassword n'est jamais propre à une config ; DriverPassword peut l'être (événement),
    on ne le retire que s'il vaut le mot de passe d'un serveur. Les deux sont réinjectés au lancement
    (inject_server_settings) et dans la copie déployée server-{id}/ que lit le bot.

    Depuis le modèle par serveur, le mot de passe trouvé dans une config partagée peut être celui de
    n'importe quel serveur : on les compare tous, sinon celui du serveur 2 restait servi à tout admin."""
    srv = raw.get("Server") if isinstance(raw, dict) else None
    if isinstance(srv, dict):
        srv.pop("AdminPassword", None)
        if srv.get("DriverPassword") and srv["DriverPassword"] in _driver_passwords():
            srv["DriverPassword"] = ""
    return raw


def _driver_passwords() -> set[str]:
    """Tous les mots de passe pilote en vigueur : le global et celui de chaque serveur."""
    pws = {os.environ.get("SERVER_DRIVER_PASSWORD", "").strip()}
    try:
        from app.models import ServerSetting
        pws |= {(r.value or "").strip() for r in
                ServerSetting.query.filter_by(key="SERVER_DRIVER_PASSWORD").all()}
    except Exception:                 # hors contexte d'appli : le global suffit
        pass
    return {p for p in pws if p}


def default_config() -> dict:
    return _default_config()


def load_config_by_name(name: str) -> dict | None:
    """Charge un fichier de config par son nom de fichier, sans toucher à la session."""
    path = _configs_dir() / name
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return _deep_merge(_default_config(), _strip_global_secrets(raw))
    except Exception:
        return None


_MODE_LABELS = {
    "GameModeType_PRACTICE":     "Practice",
    "GameModeType_RACE_WEEKEND": "Race Weekend",
    "GameModeType_FREEROAM":     "Freeroam",
    "GameModeType_INSTANT_RACE": "Course instantanée",
    "GameModeType_HOTLAP":       "Tour lancé",
    "GameModeType_RALLY":        "Rallye",
    "GameModeType_A_TO_B":       "A vers B",
    "GameModeType_TEST_DRIVE":   "Test drive",
}
_FIXED_DURATION_MODES = {"GameModeType_HOTLAP", "GameModeType_RALLY", "GameModeType_A_TO_B",
                         "GameModeType_TEST_DRIVE"}
_WEATHER_LABELS = {
    "GameModeSelectionWeatherType_CLEAR":    "Dégagé",
    "GameModeSelectionWeatherType_OVERCAST": "Nuageux",
    "GameModeSelectionWeatherType_RAIN":     "Pluie",
}


def _fmt_dur(seconds: int) -> str:
    """Formate une durée en secondes en chaîne lisible (ex: '1h30' ou '45 min')."""
    if not seconds:
        return "—"
    h, m = divmod(seconds // 60, 60)
    return f"{h}h{m:02d}" if h else f"{m} min"


def get_running_server_info(server_id: int = 1) -> dict | None:
    """
    Retourne les infos affichables de la session en cours (circuit, mode, météo,
    véhicules sélectionnés, durée de session…) ou None si le serveur est arrêté.
    Fonctionne sans contexte de session utilisateur.
    """
    from app.services.process_manager import _read_state, is_running
    if not is_running(server_id):
        return None

    state = _read_state(server_id)
    config_name = state.get("config", "")
    if not config_name:
        return None

    cfg = load_config_by_name(config_name)
    if not cfg:
        return None

    ev  = cfg.get("Event", {})
    srv = cfg.get("Server", {})
    ses = cfg.get("Sessions", {})

    track_raw = ev.get("SelectedTrackValue", "")
    from app.services.config_builder import FREEROAM_TRACK_VALUE, FREEROAM_TYPE
    if ev.get("SelectedSessionTypeValue") == FREEROAM_TYPE:
        track_raw = FREEROAM_TRACK_VALUE   # comme au lancement : le circuit choisi à l'écran ne vaut pas en freeroam
    parts = track_raw.split("|") if track_raw else []
    circuit = f"{parts[0]} — {parts[1]}" if len(parts) >= 2 else "—"
    track_km = f"{float(parts[3]) / 1000:.2f} km" if len(parts) >= 4 and float(parts[3]) else ""
    track_slug = parts[0].lower().replace(" ", "_") if parts else ""

    # traduits ici, dans la langue du visiteur ; les textes sont déjà déclarés dans admin.py (mêmes libellés)
    mode    = _(_MODE_LABELS.get(ev.get("SelectedSessionTypeValue", ""), ev.get("SelectedSessionTypeValue", "—")))
    weather = _(_WEATHER_LABELS.get(ev.get("SelectedWeatherTypeValue", ""), "—"))

    cars = ev.get("Cars", [])
    selected = [c.get("display_name") or c.get("name", "") for c in cars
                if c.get("is_selected") or c.get("IsSelected")]

    practice_dur   = _fmt_dur(ses.get("PracticeSession",   {}).get("Length", 0))
    qualifying_dur = _fmt_dur(ses.get("QualifyingSession", {}).get("Length", 0))
    warmup_dur     = _fmt_dur(ses.get("WarmupSession",     {}).get("Length", 0))
    race_dur       = _fmt_dur(ses.get("RaceSession",       {}).get("Length", 0))

    is_race_weekend_val = ev.get("SelectedSessionTypeValue") == "GameModeType_RACE_WEEKEND"

    last_type = state.get("last_session_type", "")
    if is_race_weekend_val:
        if last_type == "qualifying":
            cur_sess_key, cur_sess_label = "WarmupSession",     "Warmup"
        elif last_type == "warmup":
            cur_sess_key, cur_sess_label = "RaceSession",       "Race"
        elif last_type == "race":
            cur_sess_key, cur_sess_label = None,                "Terminé"
        else:
            cur_sess_key, cur_sess_label = "QualifyingSession", "Qualifying"
    elif ev.get("SelectedSessionTypeValue") == "GameModeType_INSTANT_RACE":
        cur_sess_key, cur_sess_label = "RaceSession", "Race"
    elif ev.get("SelectedSessionTypeValue") in _FIXED_DURATION_MODES:
        # durée imposée par le jeu : aucune durée de la config ne s'applique
        cur_sess_key, cur_sess_label = None, _MODE_LABELS[ev["SelectedSessionTypeValue"]]
    else:
        cur_sess_key, cur_sess_label = "PracticeSession", "Practice"

    session_dur_secs = ses.get(cur_sess_key, {}).get("Length", 0) if cur_sess_key else 0
    session_changed_at = state.get("session_changed_at") or state.get("started_at")

    return {
        "server_name":            srv.get("ServerName", "—"),
        "config_file":            config_name,
        "circuit":                circuit,
        "track_name":             parts[0] if parts else "—",
        "track_layout":           parts[1] if len(parts) >= 2 else "",
        "track_km":               track_km,
        "mode":                   mode,
        "weather":                weather,
        "cars":                   selected,
        "car_count":              len(selected),
        "max_players":            srv.get("MaxPlayers", "—"),
        "practice_dur":           practice_dur,
        "qualifying_dur":         qualifying_dur,
        "warmup_dur":             warmup_dur,
        "race_dur":               race_dur,
        "is_race_weekend":        is_race_weekend_val,
        "session_dur_secs":       session_dur_secs,
        "session_changed_at":     session_changed_at,
        "current_session_label":  cur_sess_label,
        "track_slug":             track_slug,
        "track_value":            track_raw,
    }


def _car_dict(car: dict, selected: bool, ballast: float, restrictor: float) -> dict:
    """Construit le dict complet d'une voiture (clés camelCase + snake_case pour ACE EVO)."""
    is_mod = bool(car.get("is_mod", False))
    return {
        "is_selected": selected,   "IsSelected": selected,
        "ballast": ballast,        "Ballast": ballast,
        "restrictor": restrictor,  "Restrictor": restrictor,
        "performance_indicator": car["performance_indicator"],
        "PerformanceIndicator":  car["performance_indicator"],
        "property_1": car.get("property_1"), "P1": car.get("property_1"),
        "property_2": car.get("property_2"), "P2": car.get("property_2"),
        "property_3": car.get("property_3"), "P3": car.get("property_3"),
        "is_mod": is_mod, "IsMod": is_mod, "IsModText": car.get("is_mod_text", ""),
        "name": car["name"], "display_name": car["display_name"],
    }


# Ce que le formulaire d'un événement règle lui-même : jamais repris de la configuration importée.
_EVENT_FORM_FIELDS = {"SelectedSessionTypeValue", "SelectedWeatherTypeValue", "SelectedTrackValue", "Cars",
                      "ShowOnlySelected", "ShowOnlyOfficial"}
_BASE_SERVER_FIELDS = ("SelectedServerTypeValue", "SelectedTuningTypeValue", "ExtraParameters")


def event_base_from_config(name: str) -> str:
    """Copie JSON des réglages d'une configuration que le formulaire d'événement ne montre pas ; "" si elle est
    absente ou illisible. Une copie : l'événement ne change pas si la configuration est modifiée ou effacée."""
    if name not in list_configs():
        return ""
    cfg = load_config_by_name(name)
    if cfg is None:
        return ""
    return json.dumps({
        "name": name,
        "Server": {k: cfg["Server"][k] for k in _BASE_SERVER_FIELDS if k in cfg["Server"]},
        "Event": {k: v for k, v in cfg["Event"].items() if k not in _EVENT_FORM_FIELDS},
        "Sessions": {s: {k: v for k, v in sess.items() if k not in ("Length", "IsVisible")}
                     for s, sess in cfg["Sessions"].items()},
    }, ensure_ascii=False)


def build_config_from_event(event) -> dict:
    """Construit un dict de config complet à partir d'un Event de la DB."""
    cfg = _default_config()
    if event.base_config:
        base = json.loads(event.base_config)
        cfg = _deep_merge(cfg, {k: base[k] for k in ("Server", "Event", "Sessions")})

    cfg["Server"]["ServerName"]     = event.title
    cfg["Server"]["MaxPlayers"]     = event.max_drivers
    cfg["Server"]["DriverPassword"] = event.password or ""
    # Lu par inject_server_settings : le mot de passe de l'événement passe avant le mot de passe global
    cfg["Server"]["OwnDriverPassword"] = bool(event.password)

    cfg["Event"]["SelectedSessionTypeValue"] = event.mode
    cfg["Event"]["SelectedWeatherTypeValue"] = event.weather
    cfg["Event"]["SelectedTrackValue"]       = event.circuit

    allowed_names = set(json.loads(event.allowed_cars or "[]"))
    try:
        cars_cfg = json.loads(event.cars_config or "{}")
    except (ValueError, TypeError):
        cars_cfg = {}

    car_list = []
    for car in load_cars():
        selected = (not allowed_names) or (car["name"] in allowed_names)
        overrides = cars_cfg.get(car["name"], {})
        try:
            ballast = float(overrides.get("ballast", 0))
        except (ValueError, TypeError):
            ballast = 0.0
        try:
            restrictor = float(overrides.get("restrictor", 0))
        except (ValueError, TypeError):
            restrictor = 0.0
        car_list.append(_car_dict(car, selected, ballast, restrictor))
    cfg["Event"]["Cars"] = car_list

    sess = cfg["Sessions"]
    # Week-end de course : 0 minute = séance sautée, sauf la course. Ailleurs, 0 = durée par défaut.
    weekend = event.mode == "GameModeType_RACE_WEEKEND"

    def seconds(minutes, default, can_skip):
        return (default if minutes is None or (minutes <= 0 and not can_skip) else max(0, minutes)) * 60
    sess["PracticeSession"]["Length"]   = seconds(event.practice_minutes,   60, weekend)
    sess["QualifyingSession"]["Length"] = seconds(event.qualifying_minutes, 30, weekend)
    sess["WarmupSession"]["Length"]     = seconds(event.warmup_minutes,     10, weekend)
    sess["RaceSession"]["Length"]       = seconds(event.race_minutes,       60, False)

    if weekend:
        for key in ("PracticeSession", "QualifyingSession", "WarmupSession", "RaceSession"):
            sess[key]["IsVisible"] = sess[key]["Length"] > 0

    return cfg


def save_event_config(event, cfg: dict) -> str:
    """Sauvegarde la config d'un événement dans CONFIGS_DIR. Retourne le nom du fichier."""
    slug = re.sub(r"[^\w\-]", "_", event.title)[:40].strip("_")
    name = f"event_{event.id}_{slug}.json"
    _atomic_write_json(_configs_dir() / name, cfg)
    return name


def save_config(data: dict):
    _atomic_write_json(_active_path(), data)


# Champs réservés aux superadmins (ports réseau)
# ExtraParameters : options de lancement (mémoire, cœurs, vérifications à la connexion…)
_SUPERADMIN_ONLY_FIELDS = {"TcpPort", "UdpPort", "HttpPort", "ExtraParameters"}

# ── Car category constants (shared by admin, events_admin, leaderboard routes) ──
CAR_PROP_MAPS: dict[str, dict[int, str]] = {
    "property_1": {0: "Road", 1: "Race", 2: "Track"},
    "property_2": {0: "Modern", 1: "Vintage", 2: "YT"},
    "property_3": {0: "ICE", 1: "EV", 2: "Hybrid"},
}
CAR_CATEGORY_ORDER: list[str] = [
    "Road", "Race", "Track", "Modern", "Vintage", "YT", "ICE", "EV", "Hybrid"
]


def annotate_cars(cars: list) -> tuple[list, float, float]:
    """Mute chaque dict voiture en place : is_mod, les labels property_X, et
    collides_with (noms affichés des AUTRES voitures partageant le même
    identifiant sélectionnable — voir load_cars() : deux mods du même
    convertisseur générique peuvent légitimement partager un identifiant ; on
    les affiche quand même tous les deux plutôt que d'en cacher un en
    silence, à charge pour cette annotation de rendre le conflit visible).
    Retourne (catégories présentes, pi_min, pi_max)."""
    by_name: dict[str, list] = {}
    for car in cars:
        by_name.setdefault(car.get("name"), []).append(car)

    present: set[str] = set()
    for car in cars:
        car["is_mod"] = bool(car.get("is_mod", False))
        for key, mapping in CAR_PROP_MAPS.items():
            val = car.get(key)
            label = mapping.get(val, "") if val is not None else ""
            car[f"{key}_label"] = label
            if label:
                present.add(label)
        car["collides_with"] = [c["display_name"] for c in by_name[car.get("name")] if c is not car]

    categories = [c for c in CAR_CATEGORY_ORDER if c in present]
    pi_values  = [c["performance_indicator"] for c in cars if c.get("performance_indicator") is not None]
    return categories, (min(pi_values) if pi_values else 0.0), (max(pi_values) if pi_values else 999.0)

# Champs numériques avec leurs contraintes (min, max)
_INT_FIELDS: dict[str, tuple[int, int]] = {
    "MaxPlayers": (1, 500),  # 0.10.1 : freeroam jusqu'à 500 (pistes : alerte stands)
    "TcpPort":    (1, 65535),
    "UdpPort":    (1, 65535),
    "HttpPort":   (1, 65535),
}

# Mapping : clé du réglage → (clé JSON, valeur par défaut). Les quatre dernières sont propres à
# chaque serveur depuis le modèle « par serveur » (server_settings) ; nom et ports viennent déjà
# de la table server (deploy_config, build_launch_args).
_GLOBAL_FIELDS: dict[str, tuple[str, object]] = {
    "SERVER_NAME":            ("ServerName",     "ACE EVO Server"),
    "SERVER_TCP_PORT":        ("TcpPort",         9700),
    "SERVER_UDP_PORT":        ("UdpPort",         9700),
    "SERVER_DRIVER_PASSWORD": ("DriverPassword",  ""),
    "SERVER_ADMIN_PASSWORD":  ("AdminPassword",   ""),
    "SERVER_ENTRY_LIST_PATH": ("EntryListPath",   ""),
    "SERVER_RESULTS_PATH":    ("ResultsPath",     ""),
}


def inject_server_settings(config: dict, server_id: int | None = None) -> dict:
    """Injecte dans config['Server'] les réglages de CE serveur (mots de passe, fichier d'engagés,
    dossier de résultats), avec repli sur la valeur globale quand le serveur n'a rien de propre.

    Sans ``server_id`` (aperçu d'une config de la bibliothèque, hors d'un serveur), on retombe sur
    les valeurs globales : c'est le comportement d'avant le modèle par serveur."""
    from app.services import server_settings
    srv = config.setdefault("Server", {})
    for env_key, (json_key, default) in _GLOBAL_FIELDS.items():
        val = server_settings.get(server_id, env_key, "").strip()
        if not val:
            continue
        if json_key == "DriverPassword" and srv.get("OwnDriverPassword") and srv.get("DriverPassword"):
            continue        # événement avec son propre mot de passe : même valeur pour le jeu et pour le bot
        if isinstance(default, int):
            try:
                srv[json_key] = int(val)
            except (ValueError, TypeError):
                pass
        else:
            srv[json_key] = val
    return config



def apply_server_patch(patch: dict, is_superadmin: bool = False) -> dict:
    config = load_config()

    # Ces champs sont désormais globaux (gérés via Paramètres → Config serveur)
    _global_json_keys = {v[0] for v in _GLOBAL_FIELDS.values()}

    server_fields = {
        "HttpPort", "SpectatorPassword",
        "EntryListUrl", "ResultsPostUrl", "SelectedServerTypeValue",
        "SelectedTuningTypeValue", "MaxPlayers", "ExtraParameters",
    }
    event_fields = {
        "SelectedSessionTypeValue", "SelectedWeatherTypeValue",
        "SelectedWeatherBehaviorValue", "SelectedInitialGripValue",
        "SelectedTrackValue", "ShowOnlySelected", "ShowOnlyOfficial",
    }

    # Aides (noms du lanceur 0.10) : Assist_<Event.…Value>, StabilityControl + StabilityControlBypass, DamageRate
    from app.services.config_builder import LAUNCHER_ASSISTS, ASSIST_VALUES, RACE_START_MODES
    for launcher_key, _ in LAUNCHER_ASSISTS:
        if patch.get(f"Assist_{launcher_key}") in ASSIST_VALUES:
            config["Event"][launcher_key] = patch[f"Assist_{launcher_key}"]
    if "StabilityControlBypass" in patch or "StabilityControl" in patch:
        config["Event"]["StabilityControlBypass"] = bool(patch.get("StabilityControlBypass"))
        try:
            config["Event"]["StabilityControl"] = float(max(0, min(100, int(patch.get("StabilityControl")))))
        except (TypeError, ValueError):
            config["Event"]["StabilityControlBypass"] = True
    if "DamageRate" in patch:
        try:
            config["Event"]["DamageRate"] = float(max(0, min(100, int(patch["DamageRate"]))))
        except (TypeError, ValueError):
            pass

    for key, value in patch.items():
        if key in _global_json_keys:
            continue  # ignoré : géré globalement via les paramètres
        if key in server_fields:
            if key in _SUPERADMIN_ONLY_FIELDS and not is_superadmin:
                continue
            if key in _INT_FIELDS:
                lo, hi = _INT_FIELDS[key]
                try:
                    value = max(lo, min(hi, int(value)))
                except (ValueError, TypeError):
                    continue
            if key == "ExtraParameters":
                from app.services.launch_options import normalize
                value = normalize(value if isinstance(value, str) else "")
            config["Server"][key] = value
        elif key in event_fields:
            config["Event"][key] = value
        elif key == "Cars":
            patch_map = {c["name"]: c for c in value}
            new_cars = []
            for car in load_cars(_current_server_id()):
                p = patch_map.get(car["name"], {})
                selected = bool(p.get("IsSelected", False))
                try:
                    ballast = float(p.get("Ballast", 0))
                except (ValueError, TypeError):
                    ballast = 0.0
                try:
                    restrictor = float(p.get("Restrictor", 0))
                except (ValueError, TypeError):
                    restrictor = 0.0
                new_cars.append(_car_dict(car, selected, ballast, restrictor))
            config["Event"]["Cars"] = new_cars
        elif key == "Sessions":
            _session_fields = {
                "forceTimeDuration", "TimeMultiplier", "IsVisible", "Name", "Duration",
                "Length", "Hour", "Minute", "MaxWaitToBox", "OvertimeWaitingNextSession",
                "MinWaitingForPlayers", "MaxWaitingForPlayers",
            }
            # Options de course (RaceSession uniquement) : champ → (bornes, défaut) ou booléen
            _race_bools = ("RaceByLaps", "MandatoryPitStop", "PitStopTyreChange", "PitStopRefuel", "CustomPenalties")
            _race_ints = {"Laps": (1, 999, 10), "PitWindow": (10, 7200, 600), "CarCutTyresOut": (1, 4, 3),
                          "WarningCountdown": (1, 20, 3), "TimePenaltySeconds": (1, 120, 5)}
            for sess_key, sess_val in value.items():
                if sess_key in config["Sessions"] and isinstance(sess_val, dict):
                    filtered = {k: v for k, v in sess_val.items() if k in _session_fields}
                    if sess_key == "RaceSession":
                        if sess_val.get("SelectedStartModeValue") in RACE_START_MODES:
                            filtered["SelectedStartModeValue"] = sess_val["SelectedStartModeValue"]
                        for k in _race_bools:
                            if k in sess_val:
                                filtered[k] = bool(sess_val[k])
                        for k, (lo, hi, dflt) in _race_ints.items():
                            if k in sess_val:
                                try:
                                    filtered[k] = max(lo, min(hi, int(sess_val[k])))
                                except (TypeError, ValueError):
                                    filtered[k] = dflt
                    config["Sessions"][sess_key].update(filtered)
                elif sess_key == "FreeroamSession" and isinstance(sess_val, dict):
                    # Session à part (pas dans les configs d'avant la 0.10) : valeurs contrôlées
                    from app.services.config_builder import freeroam_settings
                    config["Sessions"]["FreeroamSession"] = freeroam_settings(
                        {**config["Sessions"].get("FreeroamSession", {}), **sess_val})

    save_config(config)
    return config


# ── Données de référence ─────────────────────────────────────────────────────

def load_mod_cars() -> list:
    """Scanne la bibliothèque de mods partagée (MODS_DIR) : un mod = un .kspkg
    accompagné d'un .json au même format que cars.json ({"cars": [...]}).
    Reproduit exactement EventVM.LoadCars() côté ServerLauncher.exe (décompilé) :
    n'importe quel *.json du dossier est lu, chaque entrée est forcée is_mod=True."""
    mods_dir = _mods_dir()
    if not mods_dir.is_dir():
        return []
    cars = []
    for path in sorted(mods_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.warning("load_mod_cars: %s ignoré (json invalide : %s)", path, e)
            continue
        for car in data.get("cars", []):
            car = dict(car)
            car["is_mod"] = True
            cars.append(car)
    return cars


def load_official_cars() -> list:
    """Cars.json seul, sans les mods — pour distinguer catalogue officiel et mods
    (CarMeta ne doit synchroniser que les officielles, voir _sync_car_meta)."""
    try:
        with open(_cars_path(), "r", encoding="utf-8") as f:
            return json.load(f).get("cars", [])
    except FileNotFoundError:
        log.warning("load_cars: %s introuvable (ACE EVO pas encore installé ?)", _cars_path())
        return []


def load_cars(server_id: int | None = None) -> list:
    """Officielles + mods. Un mod ne peut jamais écraser une voiture officielle
    du même nom, mais deux mods qui partagent le même identifiant (même
    convertisseur générique, ex: Honda/Nissan via "ks_modded_car") apparaissent
    tous les deux — intentionnel : les cacher silencieusement rendrait la
    collision invisible au moment de construire un événement, alors qu'elle est
    déjà signalée sur la page Mods. Voir mod_scanner.scan_kspkg / la page Mods
    pour le détail de cette collision (un seul des deux sera réellement
    sélectionnable en jeu, l'autre chargera le même contenu sous un autre nom)."""
    cars = load_official_cars()
    official_names = {c["name"] for c in cars}
    # server_id donné : seulement les mods affectés à ce serveur (mod_assign), les autres
    # n'existent pas pour lui et seraient refusés par le jeu.
    allowed = None
    if server_id is not None:
        from app.services import mod_assign
        allowed = mod_assign.allowed_mod_car_names(server_id, mod_assign.enabled_server_ids())
    for car in load_mod_cars():
        if car.get("name") not in official_names and (allowed is None or car.get("name") in allowed):
            cars.append(car)
    return cars


def load_events(mode: str = "practice") -> list:
    path = _events_path(mode)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f).get("events", [])
    except FileNotFoundError:
        log.warning("load_events: %s introuvable (ACE EVO pas encore installé ?)", path)
        return []


# ── Template config vide ─────────────────────────────────────────────────────

def _default_config() -> dict:
    import os as _os

    def _env_int(key, default):
        val = _os.environ.get(key, "").strip()
        try:
            return int(val) if val else default
        except (ValueError, TypeError):
            return default

    return {
        "Server": {
            "SelectedServerTypeValue": "MultiplayerServerListSessionType_RANKED",
            "SelectedTuningTypeValue": "TuningAllowed",
            "ServerName":     _os.environ.get("SERVER_NAME",            "").strip() or "ACE EVO Server",
            "MaxPlayers":     _env_int("SERVER_MAX_PLAYERS", 8),
            "MaxPlayersLimit": 32,
            "TcpPort":        _env_int("SERVER_TCP_PORT",    9700),
            "UdpPort":        _env_int("SERVER_UDP_PORT",    9700),
            "HttpPort": 8081,
            "IsCycleEnabled": True,
            "DriverPassword": "",   # global : injecté au lancement, jamais écrit dans les configs
            "SpectatorPassword": "",
            "AdminPassword":  "",
            "EntryListUrl": "",
            "ResultsPostUrl": _results_post_url(1),
            "EntryListPath":  _os.environ.get("SERVER_ENTRY_LIST_PATH", ""),
            "ResultsPath":    _os.environ.get("SERVER_RESULTS_PATH",    ""),
        },
        "Event": {
            "SelectedSessionTypeValue": "GameModeType_PRACTICE",
            "SelectedWeatherTypeValue": "GameModeSelectionWeatherType_CLEAR",
            "SelectedWeatherBehaviorValue": "GameModeSelectionWeatherBehaviour_STATIC",
            "SelectedInitialGripValue": "InitialGrip_GREEN",
            "SelectedTrackValue": "Brands Hatch|GP|GP Time Attack|3916",  # nom du catalogue (events_*.json), pas le slug : le serveur plante sinon
            "Cars": [],
            "ShowOnlySelected": False,
            "ShowOnlyOfficial": False,
        },
        "Sessions": {
            "PracticeSession": {
                "forceTimeDuration": True, "TimeMultiplier": 1, "IsVisible": True,
                "Name": "Practice", "Duration": 0, "Length": 300,
                "Hour": 16, "Minute": 0, "MaxWaitToBox": 10,
                "OvertimeWaitingNextSession": 10, "MinWaitingForPlayers": 10, "MaxWaitingForPlayers": 30,
            },
            "QualifyingSession": {
                "forceTimeDuration": True, "TimeMultiplier": 1, "IsVisible": False,
                "Name": "Qualify", "Duration": 0, "Length": 300,
                "Hour": 16, "Minute": 0, "MaxWaitToBox": 10,
                "OvertimeWaitingNextSession": 10, "MinWaitingForPlayers": 10, "MaxWaitingForPlayers": 30,
            },
            "WarmupSession": {
                "forceTimeDuration": True, "TimeMultiplier": 1, "IsVisible": False,
                "Name": "Warmup", "Duration": 0, "Length": 300,
                "Hour": 16, "Minute": 0, "MaxWaitToBox": 10,
                "OvertimeWaitingNextSession": 10, "MinWaitingForPlayers": 10, "MaxWaitingForPlayers": 30,
            },
            "RaceSession": {
                "forceTimeDuration": False, "TimeMultiplier": 1, "IsVisible": False,
                "Name": "Race", "Duration": 0, "Length": 300,
                "Hour": 16, "Minute": 0, "MaxWaitToBox": 10,
                "OvertimeWaitingNextSession": 10, "MinWaitingForPlayers": 10, "MaxWaitingForPlayers": 30,
                # Options de course (v2.4.0), toutes désactivées : voir config_builder.race_rules
                "RaceByLaps": False, "Laps": 10,
                "MandatoryPitStop": False, "PitStopTyreChange": False, "PitStopRefuel": False, "PitWindow": 600,
                "CustomPenalties": False, "CarCutTyresOut": 3, "WarningCountdown": 3, "TimePenaltySeconds": 5,
            },
        },
    }


# ── Sauvegarde du formulaire "par-serveur" de /settings ────────────────────────

def save_server_form(current_srv, form) -> list[dict]:
    """Applique au Server les champs du formulaire par-serveur (nom, ports, webhooks Discord)
    et commit en DB. Retourne une liste d'erreurs de port sous forme structurée
    (le libellé traduit est construit par l'appelant, côté route) :
      {"field": "tcp"|"http", "type": "invalid_range"|"conflict", "port": int, "name": str|None}
    """
    from app.services.database import db
    from app.models import Server

    name = form.get("srv_name", "").strip()
    tcp  = form.get("srv_tcp_port", "").strip()
    http = form.get("srv_http_port", "").strip()
    errors: list[dict] = []

    if name:
        current_srv.name = name

    if tcp and tcp.isdigit():
        new_tcp = int(tcp)
        if not (1024 <= new_tcp <= 65535):
            errors.append({"field": "tcp", "type": "invalid_range", "port": new_tcp, "name": None})
        else:
            conflict = Server.query.filter(Server.id != current_srv.id, db.or_(
                Server.tcp_port == new_tcp, Server.udp_port == new_tcp
            )).first()
            if conflict:
                errors.append({"field": "tcp", "type": "conflict", "port": new_tcp, "name": conflict.name})
            else:
                current_srv.tcp_port = new_tcp
                current_srv.udp_port = new_tcp

    if http and http.isdigit():
        new_http = int(http)
        if not (1024 <= new_http <= 65535):
            errors.append({"field": "http", "type": "invalid_range", "port": new_http, "name": None})
        else:
            conflict = Server.query.filter(Server.id != current_srv.id, Server.http_port == new_http).first()
            if conflict:
                errors.append({"field": "http", "type": "conflict", "port": new_http, "name": conflict.name})
            else:
                current_srv.http_port = new_http

    current_srv.discord_webhook_main   = form.get("srv_discord_main",   "").strip()
    current_srv.discord_webhook_pilots = form.get("srv_discord_pilots", "").strip()
    current_srv.discord_webhook_race   = form.get("srv_discord_race",   "").strip()
    _save_per_server_settings(current_srv, form)
    db.session.commit()
    return errors


def _save_per_server_settings(current_srv, form) -> None:
    """Réglages propres à ce serveur (préfixe ``ps_``) : mots de passe du jeu, contrôle d'accès,
    seuils de classement, bot. Seuls les champs PRÉSENTS dans le formulaire sont touchés : un écran
    n'en porte qu'une partie, et il ne doit pas effacer ceux des autres écrans.

    Les cases à cocher sont doublées d'un champ caché « false », comme la page Paramètres : absente
    du formulaire, la case appartient à un autre écran et garde sa valeur."""
    from app.services import server_settings
    from app.routes.admin import _CHECKBOXES
    valeurs = {}
    for key in server_settings.PER_SERVER_KEYS:
        champ = f"ps_{key}"
        if champ not in form:
            continue
        if key in _CHECKBOXES:
            valeurs[key] = "true" if "true" in form.getlist(champ) else "false"
        else:
            valeurs[key] = form.get(champ, "").strip()
    if valeurs:
        server_settings.set_many(current_srv.id, valeurs)
