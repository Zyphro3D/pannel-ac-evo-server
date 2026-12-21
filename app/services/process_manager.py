"""
Start / stop / status of AssettoCorsaEVOServer.exe.

Modes:
  DEPLOY_MODE=native       → Windows subprocess (legacy)
  DEPLOY_MODE=docker       → Wine dans le même container (legacy)
  DEPLOY_MODE=docker_split → Panel contrôle le container aceserver via Docker socket
"""
import collections
import contextlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path

import psutil
from flask import current_app

_PROCESS_NAME = "AssettoCorsaEVOServer"
_DEPLOY_MODE  = os.environ.get("DEPLOY_MODE", "native")

# Flask app reference — set by init_watchdog to enable app_context in background threads
_app = None


def _db_context():
    """Context manager: enters app_context if _app is set, otherwise a no-op."""
    return _app.app_context() if _app else contextlib.nullcontext()

# docker_split — nom du container aceserver (défini dans docker-compose container_name)
_DOCKER_CONTAINER_NAME = os.environ.get("ACESERVER_CONTAINER_NAME", "ace-server")
# Hostname du service aceserver dans le réseau Docker (pour l'API HTTP). Doit
# matcher _DOCKER_CONTAINER_NAME : docker-compose n'enregistre le nom du
# SERVICE ("aceserver") comme alias DNS que dans certaines configurations —
# avec un container_name explicite (le cas ici), seul ce nom ("ace-server")
# est résolu par le DNS interne de Docker. L'ancien défaut "aceserver" ne
# résolvait jamais, empêchant silencieusement tout comptage de joueurs pour
# le serveur 1 (get_player_count() -> None en permanence).
_ACESERVER_HOST        = os.environ.get("ACESERVER_HOST", _DOCKER_CONTAINER_NAME)

# Per-server runtime state (keyed by server_id)
_servers: dict      = {}
_servers_lock       = threading.Lock()

# Per-server rotation lock — prevents double rotation from watchdog + webhook
_rotation_locks: dict[int, threading.Lock] = {}
_rotation_locks_meta = threading.Lock()

# Per-server state-file lock — protège la lecture-modif-écriture de .panel_state*.json
# (distinct de _rotation_lock : _write_state est appelé DEPUIS l'intérieur de _rotation_lock,
# réutiliser ce dernier ici causerait un deadlock car threading.Lock n'est pas réentrant)
_state_locks: dict[int, threading.Lock] = {}
_state_locks_meta = threading.Lock()


def _state_lock(server_id: int) -> threading.Lock:
    with _state_locks_meta:
        if server_id not in _state_locks:
            _state_locks[server_id] = threading.Lock()
        return _state_locks[server_id]

# is_running() cache for docker_split mode — avoids a Docker API call on every request
_is_running_cache: dict[int, tuple[bool, float]] = {}
_IS_RUNNING_CACHE_TTL = 5.0  # seconds

# get_player_count() cache — prevents blocking multiple Waitress workers on concurrent home page loads
_player_count_cache: dict[int, tuple[float, int | None]] = {}
_PLAYER_COUNT_TTL = 8.0  # seconds


# Mise à jour du jeu en cours : aucun serveur ne doit (re)démarrer pendant que SteamCMD écrit ses fichiers
_game_update = threading.Event()


def game_update_running() -> bool:
    return _game_update.is_set()


@contextlib.contextmanager
def game_update():
    """Met en pause surveillance, roulement et démarrages le temps d'une mise à jour du jeu.
    La pause est levée dans tous les cas, erreur comprise."""
    _game_update.set()
    try:
        yield
    finally:
        _game_update.clear()


def servers_to_stop(server_ids: list[int]) -> list[int]:
    """À appeler pendant la pause de ``game_update`` : serveurs en marche, sans passer par l'état gardé en
    mémoire. Le verrou laisse finir un démarrage commencé juste avant la pause."""
    running = []
    for sid in server_ids:
        with _rotation_lock(sid):
            _is_running_cache.pop(sid, None)
            if is_running(sid):
                running.append(sid)
    return running


def _rotation_lock(server_id: int) -> threading.Lock:
    with _rotation_locks_meta:
        if server_id not in _rotation_locks:
            _rotation_locks[server_id] = threading.Lock()
        return _rotation_locks[server_id]

log = logging.getLogger(__name__)


def _get_server(server_id: int) -> dict:
    """Returns the mutable per-server state dict, creating it on first access."""
    with _servers_lock:
        if server_id not in _servers:
            _servers[server_id] = {
                "watchdog_thread":     None,
                "watchdog_stop":       threading.Event(),
                "exe_path":            "",
                "wine_ready":          threading.Event(),
                "player_history":      collections.deque(maxlen=120),
                "player_history_lock": threading.Lock(),
                "system_warnings":     [],
                "last_history_sample": 0.0,
                "last_stats_sample":   0.0,
                "container_stats":     None,          # dict or None; updated by watchdog every ~60s
                "container_stats_hist": collections.deque(maxlen=20),  # for sparklines
                "container_name":      "",    # populated by init_watchdog
                "http_host":           "",    # hostname used for HTTP player-count API
                # shortcut: plantages gardés en mémoire, remis à zéro quand le panel redémarre ; passer en
                # base si on veut un historique
                "crash_times":         collections.deque(maxlen=100),
                "crash_streak":        0,     # plantages d'affilée, sans 10 min de marche entre eux
                "last_restart":        0.0,   # dernière relance tentée après un plantage, réussie ou non
                "restart_at":          None,  # heure de la prochaine relance, None si aucun plantage en attente
                "last_active_ts":      None,  # monotonic time last seen with players>0 (rotation idle timeout)
            }
        return _servers[server_id]


# ── Atomic file write ────────────────────────────────────────────────────────

def _atomic_write(path: Path, content: str):
    """Write content to path atomically (tmp file + os.replace) to avoid corruption."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(str(tmp), str(path))
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


# ── Path helpers ─────────────────────────────────────────────────────────────

def _state_file(server_id: int) -> Path:
    suffix = "" if server_id == 1 else f"_{server_id}"
    if _DEPLOY_MODE == "docker_split":
        base = Path(os.environ.get("ACESERVER_DIR", "/aceserver"))
        return base / f".panel_state{suffix}.json"
    return Path(__file__).parent.parent.parent / f".server_state{suffix}"


def _log_file(server_id: int) -> Path:
    suffix = "" if server_id == 1 else f"_{server_id}"
    return Path(__file__).parent.parent.parent / f".server_output{suffix}.log"


def _launch_config_path(server_id: int) -> Path:
    suffix = "" if server_id == 1 else f"_{server_id}"
    return Path(os.environ.get("ACESERVER_DIR", "/aceserver")) / f".launch_config{suffix}.json"


# ── State file ───────────────────────────────────────────────────────────────

def _read_state(server_id: int) -> dict:
    sf = _state_file(server_id)
    if sf.exists():
        try:
            return json.loads(sf.read_text())
        except Exception:
            pass
    return {}


def get_server_raw_state(server_id: int) -> dict:
    """Lit l'état persisté du serveur (config_name, run_id, pid…) même si le serveur est arrêté."""
    return _read_state(server_id)


def _write_state(pid: int, config_name: str, sc_b64: str, sd_b64: str,
                 auto_restart: bool, http_port: int = 8081, run_id: str = "",
                 server_id: int = 1):
    with _state_lock(server_id):
        sf       = _state_file(server_id)
        existing = _read_state(server_id)
        # Preserve started_at across state rewrites; set a new one only when launching a fresh process
        if pid and pid != existing.get("pid"):
            started_at = time.time()
        else:
            started_at = existing.get("started_at") or time.time()
        # run_started_at : début de ce lancement (config et run_id). started_at bouge aussi quand un
        # plantage est relancé ; un fichier de résultats d'avant le plantage reste rattaché au lancement.
        same_run = bool(existing) and existing.get("run_id") == run_id
        if not same_run:
            started_at = time.time()
        run_started_at = (existing.get("run_started_at") or existing.get("started_at") or started_at) if same_run else started_at
        _atomic_write(sf, json.dumps({
            "pid":          pid,
            "config":       config_name,
            "sc":           sc_b64,
            "sd":           sd_b64,
            "auto_restart": auto_restart,
            "http_port":    http_port,
            "run_id":       run_id,
            "started_at":   started_at,
            "run_started_at": run_started_at,
        }))


def _clear_state(server_id: int):
    with _state_lock(server_id):
        sf = _state_file(server_id)
        if sf.exists():
            sf.unlink()


def mark_restarted(server_id: int):
    """Même lancement relancé (plantage, mise à jour du jeu, machine redémarrée) : la durée de marche
    et la séance en cours repartent de zéro."""
    with _state_lock(server_id):
        state = _read_state(server_id)
        if not state:
            return
        state.setdefault("run_started_at", state.get("started_at") or time.time())
        state["started_at"] = time.time()
        state.pop("session_changed_at", None)
        state.pop("last_session_type", None)
        _atomic_write(_state_file(server_id), json.dumps(state))
    _is_running_cache.pop(server_id, None)


def update_session_state(session_type: str, server_id: int = 1):
    """Called after each result ingest to track session timing."""
    with _state_lock(server_id):
        state = _read_state(server_id)
        if not state:
            return
        state["session_changed_at"] = time.time()
        state["last_session_type"]  = session_type.lower()
        _atomic_write(_state_file(server_id), json.dumps(state))


def _sample_player_history(server_id: int):
    """Append current player count to in-memory history every ~30s."""
    srv = _get_server(server_id)
    now = time.time()
    if now - srv["last_history_sample"] < 30:
        return
    srv["last_history_sample"] = now
    count = get_player_count(server_id)
    if count is not None:
        with srv["player_history_lock"]:
            srv["player_history"].append({"ts": int(now), "count": count})


def _sample_container_stats(server_id: int):
    """Appelle Docker stats sur le container ace-server et met en cache le résultat."""
    srv = _get_server(server_id)
    now = time.time()
    if now - srv["last_stats_sample"] < 60:
        return
    srv["last_stats_sample"] = now
    try:
        container = _get_aceserver_container(server_id)
        if not container:
            return
        raw = container.stats(stream=False)

        # CPU %
        cpu      = raw["cpu_stats"]["cpu_usage"]["total_usage"]
        precpu   = raw["precpu_stats"]["cpu_usage"]["total_usage"]
        sys_cpu  = raw["cpu_stats"].get("system_cpu_usage", 0)
        presys   = raw["precpu_stats"].get("system_cpu_usage", 0)
        n_cpus   = raw["cpu_stats"].get("online_cpus") or len(raw["cpu_stats"]["cpu_usage"].get("percpu_usage", [1]))
        cpu_delta = cpu - precpu
        sys_delta = sys_cpu - presys
        cpu_pct   = round((cpu_delta / sys_delta) * n_cpus * 100, 1) if sys_delta > 0 else 0.0

        # RAM (usage sans page cache)
        mem       = raw["memory_stats"]
        mem_usage = mem["usage"] - mem.get("stats", {}).get("cache", 0)
        mem_limit = mem.get("limit", 0)
        mem_mb    = round(mem_usage / 1_048_576, 1)
        mem_lim   = round(mem_limit / 1_048_576, 1)
        mem_pct   = round(mem_usage / mem_limit * 100, 1) if mem_limit > 0 else 0.0

        # Réseau (somme de toutes les interfaces)
        nets    = raw.get("networks", {})
        rx_kb   = round(sum(v.get("rx_bytes", 0) for v in nets.values()) / 1024, 1)
        tx_kb   = round(sum(v.get("tx_bytes", 0) for v in nets.values()) / 1024, 1)

        # PIDs
        pids    = raw.get("pids_stats", {}).get("current", 0)

        srv["container_stats"] = {
            "cpu_pct":    cpu_pct,
            "mem_mb":     mem_mb,
            "mem_lim_mb": mem_lim,
            "mem_pct":    mem_pct,
            "rx_kb":      rx_kb,
            "tx_kb":      tx_kb,
            "pids":       pids,
            "sampled_at": now,
        }
        srv["container_stats_hist"].append({
            "cpu": cpu_pct, "mem": mem_pct, "tx": round(tx_kb), "pids": pids,
        })
    except Exception as e:
        log.debug("container_stats échec (server=%d): %s", server_id, e)


def get_container_stats(server_id: int = 1) -> dict | None:
    """Retourne les dernières métriques Docker mises en cache (+ historique sparklines), ou None."""
    srv   = _get_server(server_id)
    stats = srv["container_stats"]
    if stats is None:
        return None
    return {**stats, "history": list(srv["container_stats_hist"])}


def get_player_history(server_id: int = 1) -> list:
    srv = _get_server(server_id)
    with srv["player_history_lock"]:
        return list(srv["player_history"])


def _set_auto_restart(enabled: bool, server_id: int):
    with _state_lock(server_id):
        state = _read_state(server_id)
        if state:
            state["auto_restart"] = enabled
            _atomic_write(_state_file(server_id), json.dumps(state))


# ── Docker split helpers ──────────────────────────────────────────────────────

_docker_client = None
_docker_client_lock = threading.Lock()


def _get_docker_client():
    global _docker_client
    with _docker_client_lock:
        if _docker_client is None:
            import docker
            _docker_client = docker.from_env()
        return _docker_client


def _reset_docker_client():
    global _docker_client
    with _docker_client_lock:
        _docker_client = None


def _container_name(server_id: int) -> str:
    """Nom du conteneur de CE serveur. Serveur pas encore enregistré (désactivé au démarrage du panel) :
    lu en base, jamais celui du serveur 1 (« Arrêter » coupait alors le serveur principal)."""
    name = _get_server(server_id)["container_name"]
    if name or server_id == 1:
        return name or _DOCKER_CONTAINER_NAME
    from app.models import Server
    from app.services.database import db
    with _db_context():
        srv = db.session.get(Server, server_id)
        if srv is None or not srv.container_name:
            raise LookupError(f"serveur {server_id} sans conteneur connu")
        return srv.container_name


def _find_container(server_id: int):
    """Conteneur du serveur, None s'il n'existe pas. Docker injoignable : l'erreur remonte."""
    import docker as _docker
    try:
        return _get_docker_client().containers.get(_container_name(server_id))
    except _docker.errors.NotFound:
        return None
    except LookupError:
        raise
    except Exception:
        _reset_docker_client()
        raise


def _get_aceserver_container(server_id: int = 1):
    """Retourne l'objet Container Docker du serveur ACE EVO, ou None."""
    try:
        return _find_container(server_id)
    except Exception as e:
        log.debug("Container du serveur %s introuvable : %s", server_id, e)
        return None


# ── Process helpers (native/docker modes) ────────────────────────────────────

def _proc_matches(proc: psutil.Process) -> bool:
    try:
        if _DEPLOY_MODE == "docker":
            return _PROCESS_NAME in " ".join(proc.cmdline())
        return proc.is_running() and _PROCESS_NAME in proc.name()
    except (psutil.AccessDenied, psutil.NoSuchProcess):
        return False


def _prewarm_wine(server_id: int):
    log.info("Wine prefix pre-warm starting… (server=%d)", server_id)
    try:
        subprocess.run(
            ["wine", "wineboot"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=180,
        )
    except Exception as e:
        log.warning("Wine pre-warm ended: %s", e)
    finally:
        _get_server(server_id)["wine_ready"].set()
        log.info("Wine prefix ready (server=%d)", server_id)


def _extra_server_flags() -> list[str]:
    """Options facultatives du serveur de jeu. LIVE_COLLISIONS : journal ``gameplay`` en « debug »
    (une douzaine de lignes par session), qui fait écrire chaque contact au serveur.
    SERVER_LOG_DEBUG (essais, sans écran : settings.json) : catégories en plus, séparées par des
    virgules (gameplay, server, network, others). Le serveur n'accepte qu'UNE liste après -log_debug."""
    cats = [c.strip() for c in os.environ.get("SERVER_LOG_DEBUG", "").split(",")
            if c.strip() in ("gameplay", "server", "network", "others")]
    if os.environ.get("LIVE_COLLISIONS", "false").lower() == "true":
        cats.insert(0, "gameplay")
    cats = list(dict.fromkeys(cats))
    return ["-log_debug", ",".join(cats)] if cats else []


def _config_flags(config_name: str | None) -> list[str]:
    """Options de lancement choisies dans la config (Server.ExtraParameters), vérifiées contre le
    catalogue du serveur. Config illisible : lancement sans elles plutôt que pas de lancement."""
    if not config_name:
        return []
    configs_dir = Path(os.environ.get("CONFIGS_DIR", "/aceserver/configs"))
    try:
        cfg = json.loads((configs_dir / Path(config_name).name).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.warning("options de lancement de %s illisibles : %s", config_name, e)
        return []
    from app.services.launch_options import flags
    return flags(cfg)


def _write_launch_config(server_id: int, sc_b64: str, sd_b64: str, config_name: str = "") -> Path:
    """Fichier lu par l'entrypoint du container aceserver (docker_split). Un seul endroit pour
    l'écrire : le démarrage oubliait extra_args (journal debug, LIVE_COLLISIONS sans effet
    avant le premier passage au roulement)."""
    lcp = _launch_config_path(server_id)
    lcp.write_text(json.dumps({"serverconfig": sc_b64, "seasondefinition": sd_b64,
                               "extra_args": _extra_server_flags() + _server_flags(server_id)
                                             + _config_flags(config_name)}))
    return lcp


def _server_flags(server_id: int) -> list[str]:
    """Options propres au serveur (base) : -no_lobby si « Serveur local » est coché."""
    try:
        from app.models import Server
        from app.services.database import db
        with _db_context():
            srv = db.session.get(Server, server_id)
            return ["-no_lobby"] if srv is not None and srv.local_server else []
    except Exception as e:      # base illisible : on lance comme avant plutôt que de bloquer
        log.warning("options du serveur %d illisibles : %s", server_id, e)
        return []


def _launch(exe: Path, sc_b64: str, sd_b64: str, server_id: int,
            config_name: str = "") -> "subprocess.Popen | None":
    extra = _extra_server_flags() + _server_flags(server_id) + _config_flags(config_name)
    try:
        log_f = open(_log_file(server_id), "a", encoding="utf-8", errors="replace")
        try:
            if _DEPLOY_MODE == "docker":
                cmd = ["wine", str(exe), "-serverconfig", sc_b64, "-seasondefinition", sd_b64, *extra]
                return subprocess.Popen(cmd, cwd=str(exe.parent), stdout=log_f, stderr=subprocess.STDOUT)
            show_console   = _show_console()
            creation_flags = 0 if show_console else subprocess.CREATE_NO_WINDOW
            cmd = [str(exe), "-serverconfig", sc_b64, "-seasondefinition", sd_b64, *extra]
            return subprocess.Popen(
                cmd, cwd=str(exe.parent),
                stdout=None if show_console else log_f,
                stderr=None if show_console else subprocess.STDOUT,
                creationflags=creation_flags,
            )
        finally:
            log_f.close()  # parent closes; child process keeps its inherited copy
    except Exception as e:
        log.error("Failed to launch server: %s", e)
        return None


def _ensure_race_weekend_file(exe_path: Path) -> bool:
    """Crée race_weekend.seasondefinition s'il n'existe pas (requis par l'exe)."""
    f = exe_path.parent / "content" / "data" / "race_weekend.seasondefinition"
    f.parent.mkdir(parents=True, exist_ok=True)
    if f.exists():
        try:
            f.read_text(encoding="utf-8")
            return True
        except Exception:
            pass
    f.write_text(json.dumps({"name": "Race Weekend"}), encoding="utf-8")
    return True


def _show_console() -> bool:
    try:
        from flask import current_app
        return current_app.config.get("SERVER_SHOW_CONSOLE", False)
    except RuntimeError:
        return False


# ── Rotation helpers ─────────────────────────────────────────────────────────

def _rotation_next(config_name: str, server_id: int) -> str | None:
    try:
        from app.services.rotation_manager import get_next_config
        return get_next_config(config_name, server_id)
    except Exception as e:
        log.error("rotation_manager error: %s", e)
        return None


def _load_and_build_config(next_cfg: str, configs_dir: Path, server_id: int,
                           disable_cycle: bool = True):
    """Charge la config, déploie et construit les args de lancement.
    disable_cycle : le roulement est piloté par le panel, le cycle interne du jeu est coupé ;
    une simple relance (reprise, plantage) garde au contraire le réglage de la config.
    Retourne (cfg_data, sc_b64, sd_b64, new_run_id, _srv) ou None en cas d'erreur.
    """
    try:
        cfg_data = json.loads((configs_dir / next_cfg).read_text())
    except Exception as e:
        log.error("Rotation: cannot load config %r: %s", next_cfg, e)
        return None
    if disable_cycle:
        cfg_data.setdefault("Server", {})["IsCycleEnabled"] = False
    try:
        from app.services import config_builder
        from app.models import Server as _Server
        from app.services.database import db as _db
        from app.services.server_config import deploy_config as _deploy_config
        from app.services.server_config import inject_server_settings
        # Comme _do_start et rotation_start : sans ça, le serveur relancé par la rotation
        # perd les mots de passe globaux (un serveur privé redevient ouvert).
        inject_server_settings(cfg_data, server_id=server_id)
        with _db_context():
            _srv = _db.session.get(_Server, server_id)
            _deploy_config(next_cfg, server_id)
            # Dans le contexte de l'appli : l'URL de résultats y reçoit son jeton sig.
            sc_b64, sd_b64 = config_builder.build_launch_args(
                cfg_data,
                tcp_listener=_srv.tcp_port if _srv else None,
                udp_listener=_srv.udp_port if _srv else None,
                server_name=_srv.name     if _srv else None,
                server_id=server_id,
            )
    except Exception as e:
        log.error("Rotation: build_launch_args failed for %r: %s", next_cfg, e)
        return None
    return cfg_data, sc_b64, sd_b64, uuid.uuid4().hex, _srv


def _rotation_notify_discord(from_cfg: str, next_cfg: str, cfg_data: dict, server_id: int):
    try:
        from app.services import discord_notifier
        from app.models import Server as _Server
        from app.services.database import db as _db
        with _db_context():
            _rot_srv = _db.session.get(_Server, server_id)
            discord_notifier.notify_rotation_advance(from_cfg, next_cfg, cfg_data,
                                                     server_id=server_id,
                                                     server_name=_rot_srv.name if _rot_srv else "")
    except Exception:
        pass


def _watchdog_rotate_docker(container, next_cfg: str, auto_restart: bool,
                             from_cfg: str = "", server_id: int = 1) -> bool:
    """Passe à la prochaine config du roulement (container en cours ou arrêté).
    False : cette config ne peut pas être lancée, le serveur n'a pas été touché."""
    if _game_update.is_set():
        return True
    configs_dir = Path(os.environ.get("CONFIGS_DIR", "/aceserver/configs"))
    result = _load_and_build_config(next_cfg, configs_dir, server_id)
    if result is None:
        return False
    cfg_data, sc_b64, sd_b64, new_run_id, _srv = result

    try:
        _write_launch_config(server_id, sc_b64, sd_b64, next_cfg)
        container.reload()
        if container.status == "running":
            container.restart(timeout=10)
        else:
            container.start()
        http_port = (_srv.http_port if _srv else None) or int(os.environ.get("ACESERVER_HTTP_PORT", "8081"))
        _write_state(0, next_cfg, sc_b64, sd_b64, auto_restart, http_port,
                     run_id=new_run_id, server_id=server_id)
        log.info("Rotation: started %r (run=%s)", next_cfg, new_run_id)
        _rotation_notify_discord(from_cfg, next_cfg, cfg_data, server_id)
    except Exception as e:
        log.error("Rotation: failed to start container for %r: %s", next_cfg, e)
        _launch_config_path(server_id).unlink(missing_ok=True)
    return True


def _watchdog_rotate_native(exe: Path, next_cfg: str, auto_restart: bool,
                             from_cfg: str = "", server_id: int = 1) -> bool:
    """Lance le serveur natif avec la prochaine config du roulement.
    False : cette config ne peut pas être lancée."""
    configs_dir = Path(os.environ.get("CONFIGS_DIR", str(exe.parent / "configs")))
    result = _load_and_build_config(next_cfg, configs_dir, server_id)
    if result is None:
        return False
    cfg_data, sc_b64, sd_b64, new_run_id, _srv = result

    if cfg_data.get("Event", {}).get("SelectedSessionTypeValue") == "GameModeType_RACE_WEEKEND":
        _ensure_race_weekend_file(exe)
    try:
        with open(_log_file(server_id), "a", encoding="utf-8") as lf:
            lf.write(f"\n[rotation] Starting next config: {next_cfg}\n")
    except Exception:
        pass
    proc = _launch(exe, sc_b64, sd_b64, server_id, next_cfg)
    if proc:
        _write_state(proc.pid, next_cfg, sc_b64, sd_b64, auto_restart,
                     run_id=new_run_id, server_id=server_id)
        log.info("Rotation: started %r (PID=%d)", next_cfg, proc.pid)
        _rotation_notify_discord(from_cfg, next_cfg, cfg_data, server_id)
    else:
        log.error("Rotation: failed to launch %r", next_cfg)
    return True


# ── Rotation webhook-driven ──────────────────────────────────────────────────

def try_rotation_advance(session_type: str, config_name: str, server_id: int = 1):
    """
    Appelé depuis le webhook de fin de session (results_ingest).
    ACE EVO garde son processus en vie après une session — le container ne s'arrête
    pas forcément. On déclenche donc la rotation ici, sans attendre la mort du process.

    Règle "dernière session" :
      - Config Practice  → toujours la dernière (une seule session par run)
      - Config Race Weekend → uniquement après la session "Race"
    """
    import threading, time

    try:
        from app.services.rotation_manager import get_rotation, get_next_config
        rot = get_rotation(server_id)
        if not rot.get("enabled"):
            return

        next_cfg = get_next_config(config_name, server_id)
        if next_cfg is None:
            return

        # Charger la config courante pour déterminer son mode (sans contexte Flask)
        configs_dir = Path(os.environ.get("CONFIGS_DIR", "/aceserver/configs"))
        try:
            cfg_data  = json.loads((configs_dir / config_name).read_text())
            game_mode = cfg_data.get("Event", {}).get("SelectedSessionTypeValue", "")
        except Exception:
            game_mode = ""

        is_race_weekend = (game_mode == "GameModeType_RACE_WEEKEND")
        is_last_session = (not is_race_weekend) or (session_type.lower() == "race")

        if not is_last_session:
            log.debug("Rotation: session %r pas finale pour %r, skip", session_type, config_name)
            return

        state        = _read_state(server_id)
        auto_restart = state.get("auto_restart", False)
        run_id       = state.get("run_id")
        log.info("Rotation (webhook): %r → %r (session=%r)", config_name, next_cfg, session_type)

    except Exception as e:
        log.error("try_rotation_advance: %s", e)
        return

    def _rotate():
        time.sleep(3)  # Laisse ACE EVO finir d'écrire ses fichiers résultats
        lock = _rotation_lock(server_id)
        if not lock.acquire(blocking=False):
            log.info("Rotation (webhook): rotation déjà en cours sur serveur %d, skip", server_id)
            return
        try:
            # Évite la double rotation si le watchdog a déjà avancé la config
            current = _read_state(server_id)
            if current.get("config") != config_name or current.get("run_id") != run_id:
                log.info("Rotation (webhook): state déjà avancé par watchdog, skip")
                return
            if _DEPLOY_MODE == "docker_split":
                container = _get_aceserver_container(server_id)
                if not container:
                    return
                _watchdog_rotate_docker(container, next_cfg, auto_restart,
                                        from_cfg=config_name, server_id=server_id)
            else:
                exe_path = _get_server(server_id)["exe_path"]
                if exe_path:
                    _watchdog_rotate_native(Path(exe_path), next_cfg, auto_restart,
                                            from_cfg=config_name, server_id=server_id)
        finally:
            lock.release()

    threading.Thread(target=_rotate, daemon=True,
                     name=f"rotation-webhook-{server_id}").start()


def _check_idle_rotation(server_id: int):
    """Avance le roulement si aucun joueur n'est connecté depuis idle_timeout_minutes.
    Complète try_rotation_advance() (déclenché par la fin de session) pour le cas où
    personne ne joue jamais : sans ça, le serveur reste bloqué sur la même config
    indéfiniment puisqu'aucun résultat de session n'est jamais posté."""
    from app.services.rotation_manager import get_rotation, get_next_config
    rot = get_rotation(server_id)
    idle_minutes = rot.get("idle_timeout_minutes", 0)
    if not rot.get("enabled") or not idle_minutes:
        return

    srv   = _get_server(server_id)
    count = get_player_count(server_id)
    if count is None:
        return  # API du serveur de jeu temporairement injoignable — on ignore ce tour

    now = time.monotonic()
    if count > 0 or srv["last_active_ts"] is None:
        srv["last_active_ts"] = now
        return
    if now - srv["last_active_ts"] < idle_minutes * 60:
        return

    state       = _read_state(server_id)
    config_name = state.get("config", "")
    next_cfg    = get_next_config(config_name, server_id)
    if next_cfg is None:
        srv["last_active_ts"] = now  # évite de re-tester en boucle en fin de roulement sans cycle
        return

    lock = _rotation_lock(server_id)
    if not lock.acquire(blocking=False):
        return
    try:
        current = _read_state(server_id)
        if current.get("config") != config_name:
            return  # déjà avancé entre-temps (webhook ou une autre itération)
        srv["last_active_ts"] = now
        log.info("Rotation (inactivité): %r -> %r après %d min sans joueur (server=%d)",
                 config_name, next_cfg, idle_minutes, server_id)
        if _DEPLOY_MODE == "docker_split":
            container = _get_aceserver_container(server_id)
            if container:
                _watchdog_rotate_docker(container, next_cfg, state.get("auto_restart", False),
                                        from_cfg=config_name, server_id=server_id)
        else:
            exe_path = _get_server(server_id)["exe_path"]
            if exe_path:
                _watchdog_rotate_native(Path(exe_path), next_cfg, state.get("auto_restart", False),
                                        from_cfg=config_name, server_id=server_id)
    finally:
        lock.release()


# ── Watchdog ─────────────────────────────────────────────────────────────────

def get_crash_times(server_id: int = 1) -> list[float]:
    """Heures des plantages vus par le watchdog depuis le démarrage du panel."""
    return list(_get_server(server_id)["crash_times"])


# Attente avant chaque relance d'affilée : un plantage isolé repart aussitôt, un serveur qui plante en
# boucle n'est plus relancé toutes les 10 s (480 fois en 1 h 25 le 13/12/2026).
_CRASH_DELAYS  = (0, 10, 30, 60, 300)
_CRASH_LOOP    = len(_CRASH_DELAYS)   # à partir de ce plantage d'affilée : « plante en boucle »
_CRASH_RESET_S = 600                  # marche sans plantage qui remet le compte à zéro


def in_crash_loop(server_id: int = 1) -> bool:
    return _get_server(server_id)["crash_streak"] >= _CRASH_LOOP


def _crash_reset(server_id: int):
    """Démarrage ou arrêt demandé par quelqu'un : les plantages d'avant ne comptent plus."""
    srv = _get_server(server_id)
    srv["crash_streak"], srv["restart_at"] = 0, None
    from app.services import discord_notifier
    discord_notifier.forget_crash(server_id)


def _crash_settled(server_id: int, state: dict):
    """Serveur en marche depuis assez longtemps : la série de plantages est finie."""
    srv = _get_server(server_id)
    srv["restart_at"] = None
    if srv["crash_streak"] and time.time() - (state.get("started_at") or 0) >= _CRASH_RESET_S:
        looping = in_crash_loop(server_id)
        srv["crash_streak"] = 0
        if looping:
            _watchdog_notify_recovered(server_id, ok=True)


def _crash_restart_due(server_id: int, state: dict) -> bool:
    """Appelée à chaque passage tant que le serveur est tombé. Compte et annonce le plantage une seule
    fois, puis répond True quand l'attente avant la relance est écoulée."""
    srv = _get_server(server_id)
    now = time.time()
    if srv["restart_at"] is None:
        if now - max(state.get("started_at") or 0, srv["last_restart"]) >= _CRASH_RESET_S:
            srv["crash_streak"] = 0
        srv["crash_streak"] += 1
        delay = _CRASH_DELAYS[min(srv["crash_streak"], len(_CRASH_DELAYS)) - 1]
        srv["restart_at"] = now + delay
        log.warning("Watchdog: serveur %d tombé (%d d'affilée), relance dans %d s",
                    server_id, srv["crash_streak"], delay)
        _watchdog_notify_crash(state.get("config", ""), restarting=True, server_id=server_id)
    if now < srv["restart_at"]:
        return False
    srv["restart_at"], srv["last_restart"] = None, now
    return True


def _watchdog_notify_crash(config_name: str, restarting: bool, server_id: int):
    _get_server(server_id)["crash_times"].append(time.time())
    try:
        from app.services import discord_notifier
        from app.models import Server as _Server
        from app.services.database import db as _db
        with _db_context():
            _crash_srv = _db.session.get(_Server, server_id)
            discord_notifier.notify_crash(config_name, restarting=restarting,
                                          server_id=server_id,
                                          server_name=_crash_srv.name if _crash_srv else "",
                                          looping=in_crash_loop(server_id))
    except Exception:
        pass


def _watchdog_notify_recovered(server_id: int, ok: bool):
    """Passe le message Discord du plantage au vert (serveur reparti) ou au rouge (échec)."""
    try:
        from app.services import discord_notifier
        discord_notifier.notify_crash_recovered(server_id, ok=ok)
    except Exception:
        pass


def _watchdog_handle_docker(container, state, server_id: int):
    """Gère un container stoppé : rotation ou redémarrage. Retourne True si l'itération doit continuer."""
    auto_restart = state.get("auto_restart", False)
    config_name  = state.get("config", "")
    next_cfg     = _rotation_next(config_name, server_id)

    if not auto_restart and next_cfg is None:
        return True

    try:
        container.reload()
    except Exception:
        return True
    if container.status == "running":
        _crash_settled(server_id, state)
        return True

    if _game_update.is_set():
        return True
    crashed = not _stopped_is_rotation(server_id, state, next_cfg)
    if crashed and not _crash_restart_due(server_id, state):
        return True

    with _rotation_lock(server_id):
        # Relu sous le verrou : arrêt demandé, démarrage ou mise à jour du jeu survenus depuis
        current = _read_state(server_id)
        if _game_update.is_set() or current.get("run_id") != state.get("run_id") or not current:
            return True
        if next_cfg is not None and _watchdog_rotate_docker(container, next_cfg, auto_restart,
                                                            from_cfg=config_name, server_id=server_id) is not False:
            if crashed:
                _crash_restarted(server_id, ok=_read_state(server_id).get("run_id") != state.get("run_id"))
            return True
        if not auto_restart:
            return True
        # pas de roulement, ou config suivante impossible à lancer : on relance celle qui tournait
        log.warning("Watchdog: container aceserver stoppé, redémarrage…")
        _rebuild_launch_config(server_id)      # repartir avec les réglages courants du panel
        try:
            container.start()
            mark_restarted(server_id)
            log.info("Watchdog: container aceserver redémarré")
            _crash_restarted(server_id, ok=True)
        except Exception as e:
            log.error("Watchdog: échec redémarrage container : %s", e)
            _crash_restarted(server_id, ok=False)
    return True


_ROTATION_MIN_RUN_S = 120


def _stopped_is_rotation(server_id: int, state: dict, next_cfg: str | None) -> bool:
    """Arrêt normal de fin de séance, suivi du roulement. Un serveur tombé dans les 2 min qui suivent son
    lancement a planté : sans ce tri, deux configs qui plantent se relançaient l'une l'autre sans pause."""
    if _get_server(server_id)["restart_at"] is not None:
        return False        # plantage déjà compté, en attente de relance
    return next_cfg is not None and time.time() - (state.get("started_at") or 0) >= _ROTATION_MIN_RUN_S


def _crash_restarted(server_id: int, ok: bool):
    """En boucle, le message Discord ne passe au vert qu'après 10 min de marche (_crash_settled)."""
    if not in_crash_loop(server_id):
        _watchdog_notify_recovered(server_id, ok=ok)


def _watchdog_handle_native(srv, state, server_id: int):
    """Gère un processus natif stoppé : rotation ou redémarrage."""
    auto_restart = state.get("auto_restart", False)
    config_name  = state.get("config", "")
    next_cfg     = _rotation_next(config_name, server_id)

    if not auto_restart and next_cfg is None:
        return

    pid   = state.get("pid")
    alive = False
    if pid:
        try:
            alive = _proc_matches(psutil.Process(pid))
        except psutil.NoSuchProcess:
            pass
    if alive:
        _crash_settled(server_id, state)
        return
    crashed = not _stopped_is_rotation(server_id, state, next_cfg)
    if crashed and not _crash_restart_due(server_id, state):
        return

    exe    = Path(srv["exe_path"])
    run_id = state.get("run_id", "")

    rotated = False
    if next_cfg is not None:
        with _rotation_lock(server_id):
            rotated = _watchdog_rotate_native(exe, next_cfg, auto_restart,
                                              from_cfg=config_name, server_id=server_id) is not False
        if rotated and crashed:
            _crash_restarted(server_id, ok=_read_state(server_id).get("run_id") != run_id)
    if not rotated and auto_restart:     # pas de roulement, ou config suivante impossible à lancer
        sc = state.get("sc", "")
        sd = state.get("sd", "")
        log.warning("Watchdog: server crashed, restarting…")
        try:
            with open(_log_file(server_id), "a", encoding="utf-8") as lf:
                lf.write("\n[watchdog] Server crash detected — restarting…\n")
        except Exception:
            pass
        proc = _launch(exe, sc, sd, server_id, config_name)
        if proc:
            _write_state(proc.pid, config_name, sc, sd, auto_restart,
                         run_id=run_id, server_id=server_id)
            log.info("Watchdog: restarted with PID %d", proc.pid)
            _crash_restarted(server_id, ok=True)
        else:
            log.error("Watchdog: restart failed")
            _crash_restarted(server_id, ok=False)


def _watchdog_loop(server_id: int):
    srv = _get_server(server_id)
    log.info("Watchdog started (mode=%s, server=%d)", _DEPLOY_MODE, server_id)
    while not srv["watchdog_stop"].wait(timeout=10):
        if _game_update.is_set():
            continue
        try:
            if is_running(server_id):
                _sample_player_history(server_id)
                _check_idle_rotation(server_id)
                if _DEPLOY_MODE == "docker_split":
                    _sample_container_stats(server_id)

            state = _read_state(server_id)
            if not state:
                continue

            if _DEPLOY_MODE == "docker_split":
                container = _get_aceserver_container(server_id)
                if container:
                    _watchdog_handle_docker(container, state, server_id)
            else:
                _watchdog_handle_native(srv, state, server_id)
        except Exception:
            # Une exception non gérée ici tuerait le thread daemon en silence : plus de
            # détection de crash, plus de rotation, plus d'échantillonnage jusqu'au
            # redémarrage du panel. On log et on continue à la prochaine itération.
            log.exception("Watchdog: erreur non gérée (server=%d)", server_id)

    log.info("Watchdog stopped (server=%d)", server_id)


def _start_watchdog(server_id: int):
    srv = _get_server(server_id)
    if srv["watchdog_thread"] and srv["watchdog_thread"].is_alive():
        return
    srv["watchdog_stop"].clear()
    t = threading.Thread(
        target=_watchdog_loop,
        args=(server_id,),
        daemon=True,
        name=f"server-watchdog-{server_id}",
    )
    srv["watchdog_thread"] = t
    t.start()


def forget_server(server_id: int):
    """Serveur supprimé : efface son état et son lancement. SQLite redonne son numéro au prochain serveur
    créé, qui démarrait tout seul sur l'ancienne config."""
    with _rotation_lock(server_id):     # laisse finir un passage du watchdog
        _launch_config_path(server_id).unlink(missing_ok=True)
        _clear_state(server_id)
        _crash_reset(server_id)
    for cache in (_is_running_cache, _player_count_cache):
        cache.pop(server_id, None)
    with _servers_lock:
        _servers.pop(server_id, None)


def rename_config_in_state(old_name: str, new_name: str, server_id: int):
    """Config renommée pendant que le serveur tourne dessus : sans ça, le roulement ne la retrouve plus."""
    with _state_lock(server_id):
        state = _read_state(server_id)
        if state.get("config") == old_name:
            state["config"] = new_name
            _atomic_write(_state_file(server_id), json.dumps(state))


def stop_watchdog(server_id: int):
    """Arrête définitivement le watchdog d'un serveur (ex: suppression du serveur)."""
    with _servers_lock:
        if server_id not in _servers:
            return
        srv = _servers[server_id]
    srv["watchdog_stop"].set()


def stop_all_watchdogs():
    """Arrête tous les watchdogs (arrêt du panel) : à l'extinction, les serveurs de jeu s'arrêtent en
    même temps que lui, et un watchdog encore actif y verrait des plantages à relancer.
    Appelée depuis un gestionnaire de signal : ne prend aucun verrou."""
    for srv in list(_servers.values()):
        srv["watchdog_stop"].set()


def _check_docker_restart_policy(server_id: int) -> None:
    """Vérifie que le container a restart:no — sinon double lancement possible.

    Sous Podman piloté par Quadlet, `HostConfig.RestartPolicy` reste « no » : la relance est
    portée par le `Restart=` de l'unité systemd, que le panneau ne peut pas lire (il n'a ni le
    bus de session ni le dossier des unités, et c'est voulu — décision #7639). Le contrôle
    passerait donc en silence alors qu'un `Restart=always` dans l'unité provoque exactement le
    double lancement qu'il existe pour empêcher. Le conteneur créé par Quadlet porte l'étiquette
    `PODMAN_SYSTEMD_UNIT` : on s'en sert pour dire ce qu'on ne peut pas vérifier (#7645)."""
    try:
        container = _get_aceserver_container(server_id)
        if not container:
            return
        unit = (container.attrs.get("Config", {}).get("Labels") or {}).get("PODMAN_SYSTEMD_UNIT")
        if unit:
            msg = (
                f"Le serveur de jeu tourne dans l'unité systemd '{unit}' (Podman/Quadlet). "
                f"Le panneau ne peut pas y lire la politique de relance : vérifiez vous-même que "
                f"l'unité ne porte ni section [Install], ni 'Restart=' autre que 'no'. "
                f"Le watchdog du panneau gère déjà les redémarrages — une relance par systemd "
                f"provoquerait un double lancement du serveur."
            )
            _add_system_warning(server_id, msg)
            log.warning("CONFIG: %s", msg)
            return
        policy = container.attrs.get("HostConfig", {}).get("RestartPolicy", {}).get("Name", "no")
        if policy != "no":
            name = _container_name(server_id)
            msg = (
                f"Le container '{name}' a la politique "
                f"restart='{policy}' au lieu de 'no'. "
                f"Le watchdog du panel gère déjà les redémarrages — "
                f"une politique Docker active peut provoquer un double lancement du serveur. "
                f"Corrigez restart: \"no\" dans votre docker-compose.yml puis relancez docker compose up -d."
            )
            _add_system_warning(server_id, msg)
            log.warning("CONFIG: %s", msg)
    except Exception as e:
        log.debug("Impossible de vérifier la politique restart : %s", e)


def _add_system_warning(server_id: int, msg: str) -> None:
    """Ajoute un avertissement de configuration, une seule fois (serveur réactivé : déjà signalé)."""
    warnings = _get_server(server_id)["system_warnings"]
    if msg not in warnings:
        warnings.append(msg)


# Un container tué par un redémarrage de la machine est marqué « sorti » par Docker au moment où
# le démon redémarre, donc juste APRÈS le démarrage de la machine : marge pour ce délai.
_REBOOT_EXIT_MARGIN = 180


def _host_boot_time() -> float | None:
    """Heure de démarrage de la machine (les containers partagent le noyau de l'hôte)."""
    try:
        with open("/proc/uptime") as f:
            return time.time() - float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _docker_time(value: str) -> float | None:
    """Horodatage Docker (« 2026-10-23T18:54:56.123456789Z ») en secondes ; None si absent ou jamais."""
    from datetime import datetime, timezone
    try:
        t = datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return t.timestamp() if t.year > 2000 else None   # « 0001-01-01 » = container jamais arrêté


def _refresh_launch_results_url(server_id: int) -> bool:
    """Refait l'URL de résultats du fichier de lancement pour CE serveur.

    La reprise rejoue le fichier de lancement tel quel : écrit par une version d'avant le
    correctif multi-serveur, il peut porter un « ?server_id=1 » figé ou une URL sans jeton,
    et le serveur 2 enverrait ses résultats au nom du serveur 1 jusqu'à la prochaine relance
    depuis le panel. Retourne True si le fichier a été réécrit."""
    from app.services.encoder import decode_config, encode_serverconfig
    from app.services.server_config import _results_post_url
    lcp = _launch_config_path(server_id)
    if not lcp.exists():
        return False
    launch = json.loads(lcp.read_text(encoding="utf-8"))
    cfg = decode_config(launch["serverconfig"])
    with _db_context():        # dans le contexte de l'appli, l'URL reçoit son jeton sig
        url = _results_post_url(server_id)
    if cfg.get("results_post_url") == url:
        return False
    cfg["results_post_url"] = url
    launch["serverconfig"] = encode_serverconfig(cfg)
    _atomic_write(lcp, json.dumps(launch))
    return True


def _rebuild_launch_config(server_id: int) -> bool:
    """Réécrit le fichier de lancement depuis la config courante, avant de relancer le container.

    L'entrypoint rejoue ce fichier tel quel : une relance par le panel (reprise après coupure de
    la machine, redémarrage après plantage) repartait donc avec les réglages figés au dernier
    démarrage par l'admin — contrôle d'accès, mots de passe globaux, ports, options de lancement.
    Un serveur pouvait garder des semaines un réglage périmé sans que rien ne le signale.
    False : rien n'a pu être reconstruit, l'appelant rejoue l'ancien fichier.
    Appelée seulement depuis les relances docker_split, seul mode à avoir un fichier de lancement."""
    config_name = _read_state(server_id).get("config", "")
    if not config_name:
        return False
    try:
        configs_dir = Path(os.environ.get("CONFIGS_DIR", "/aceserver/configs"))
        result = _load_and_build_config(config_name, configs_dir, server_id, disable_cycle=False)
        if result is None:
            return False
        _, sc_b64, sd_b64, _run_id, _srv = result
        _write_launch_config(server_id, sc_b64, sd_b64, config_name)
        log.info("Relance : réglages du panel réappliqués (server=%d, config=%s)",
                 server_id, config_name)
        return True
    except Exception as e:     # relancer le serveur passe avant : l'ancien fichier fera l'affaire
        log.warning("Relance : fichier de lancement non reconstruit (server=%d) : %s", server_id, e)
        return False


def _resume_after_host_reboot(server_id: int) -> bool:
    """Relance un serveur de jeu arrêté par un redémarrage de la machine.

    Le fichier d'état existe tant que le serveur doit tourner (un arrêt volontaire l'efface) et
    les containers aceserver ont restart: "no" (le watchdog gère les redémarrages) : sans cette
    reprise, une coupure de la machine laissait les serveurs arrêtés jusqu'à une action manuelle.
    Un plantage ou un arrêt survenu après le démarrage de la machine n'est pas concerné."""
    if not _read_state(server_id):
        return False
    container = _get_aceserver_container(server_id)
    if not container:
        return False
    container.reload()
    if container.status == "running":
        return False
    boot = _host_boot_time()
    finished = _docker_time(container.attrs.get("State", {}).get("FinishedAt", ""))
    if boot is None or finished is None or not (boot - 5 <= finished <= boot + _REBOOT_EXIT_MARGIN):
        return False
    log.warning("Reprise : serveur %d arrêté par le redémarrage de la machine, relance", server_id)
    if not _rebuild_launch_config(server_id):
        try:
            _refresh_launch_results_url(server_id)
        except Exception as e:     # l'URL est un confort : la relance du serveur passe avant
            log.warning("Reprise : URL de résultats non refaite (server=%d) : %s", server_id, e)
    container.start()
    mark_restarted(server_id)
    return True


def init_watchdog(exe_path: str, server_id: int = 1,
                  container_name: str = "", http_host: str = "", app=None):
    global _app
    if app is not None:
        _app = app
    srv = _get_server(server_id)
    srv["exe_path"]       = exe_path
    srv["container_name"] = container_name or (_DOCKER_CONTAINER_NAME if server_id == 1 else "")
    srv["http_host"]      = http_host or _ACESERVER_HOST
    if _DEPLOY_MODE == "docker":
        threading.Thread(
            target=_prewarm_wine, args=(server_id,),
            daemon=True, name=f"wine-prewarm-{server_id}",
        ).start()
    else:
        srv["wine_ready"].set()
    if _DEPLOY_MODE == "docker_split":
        _check_docker_restart_policy(server_id)
        try:
            _resume_after_host_reboot(server_id)
        except Exception as e:
            log.error("Reprise après redémarrage impossible (server=%d) : %s", server_id, e)
    _start_watchdog(server_id)


# ── Public API ───────────────────────────────────────────────────────────────

def get_system_warnings(server_id: int = 1) -> list[str]:
    """Retourne les avertissements de configuration détectés au démarrage."""
    return list(_get_server(server_id)["system_warnings"])


def is_running(server_id: int = 1) -> bool:
    if _DEPLOY_MODE == "docker_split":
        # Check cache first (5s TTL) to avoid a Docker API call on every Flask request
        cached = _is_running_cache.get(server_id)
        if cached is not None:
            result, ts = cached
            if time.monotonic() - ts < _IS_RUNNING_CACHE_TTL:
                return result
        # L'intention de faire tourner le serveur est indiquée par le fichier de config
        if not _launch_config_path(server_id).exists():
            _is_running_cache[server_id] = (False, time.monotonic())
            return False
        container = _get_aceserver_container(server_id)
        if not container:
            _is_running_cache[server_id] = (False, time.monotonic())
            return False
        try:
            container.reload()
        except Exception:
            _is_running_cache[server_id] = (False, time.monotonic())
            return False
        result = container.status == "running"
        _is_running_cache[server_id] = (result, time.monotonic())
        return result

    # native / docker
    state = _read_state(server_id)
    pid   = state.get("pid")
    if pid:
        try:
            if _proc_matches(psutil.Process(pid)):
                return True
        except psutil.NoSuchProcess:
            pass

    # Cache avant le scan de tous les processus système (coûteux sans PID valide)
    cached = _is_running_cache.get(server_id)
    if cached is not None:
        result, ts = cached
        if time.monotonic() - ts < _IS_RUNNING_CACHE_TTL:
            return result
    result = any(_proc_matches(proc) for proc in psutil.process_iter(["name", "cmdline"]))
    _is_running_cache[server_id] = (result, time.monotonic())
    return result


def _without_bot(clients: int, server_id: int) -> int:
    """Le bot du panel reste connecté en permanence (canal UDP, v2.7.0) et le jeu le compte comme un
    joueur : un serveur vide en annonçait 1, et le roulement par inactivité ne partait jamais."""
    from app.services import ace_tcp_client
    return max(0, clients - 1) if ace_tcp_client.is_connected(server_id) else clients


def get_player_count(server_id: int = 1) -> int | None:
    now = time.monotonic()
    cached = _player_count_cache.get(server_id)
    if cached and now - cached[0] < _PLAYER_COUNT_TTL:
        return cached[1]
    state = _read_state(server_id)
    if _DEPLOY_MODE == "docker_split":
        # Serveurs ajoutés : http_port est le port publié sur la machine ; dans son conteneur, le jeu
        # écoute toujours sur 8081 (server_docker). Le serveur 1 publie le port sur lequel il écoute.
        port      = state.get("http_port", 8081) if server_id == 1 else 8081
        http_host = _get_server(server_id)["http_host"] or (_ACESERVER_HOST if server_id == 1 else "")
        if not http_host:
            return None         # serveur désactivé, jamais enregistré : ne pas compter les joueurs du serveur 1
        url       = f"http://{http_host}:{port}/"
    else:
        port = state.get("http_port", 8081)
        url  = f"http://127.0.0.1:{port}/"
    try:
        with urllib.request.urlopen(url, timeout=1) as r:
            data = json.loads(r.read())
            result = _without_bot(data.get("clients", 0), server_id)
    except Exception:
        result = None
    _player_count_cache[server_id] = (now, result)
    return result


def start_server(serverconfig_b64: str, seasondefinition_b64: str,
                 config_name: str, auto_restart: bool = False,
                 server_id: int = 1, http_port: int | None = None) -> dict:
    with _rotation_lock(server_id):
        if _game_update.is_set():
            return {"ok": False, "error": "game_update_running"}
        _is_running_cache.pop(server_id, None)  # invalidate cache before state change
        if is_running(server_id):
            return {"ok": False, "error": "server_already_running"}
        _crash_reset(server_id)

        # Identifiant unique pour ce run — toutes les sessions de ce démarrage partageront ce run_id.
        # Généré ici (démarrage explicite admin/scheduler), jamais recalculé par le watchdog.
        run_id = uuid.uuid4().hex

        if _DEPLOY_MODE == "docker_split":
            # Dossier de mods propre au serveur (mod_assign) : un mod affecté à un autre serveur
            # ne doit pas être exigé des joueurs de celui-ci.
            try:
                from app.services import mod_assign
                mod_assign.sync_server_mods(server_id, mod_assign.enabled_server_ids())
            except Exception as e:
                log.error("start_server: mods du serveur %d non synchronisés : %s", server_id, e)
            lcp = _write_launch_config(server_id, serverconfig_b64, seasondefinition_b64, config_name)
            try:
                container = _get_aceserver_container(server_id)
                if not container:
                    lcp.unlink(missing_ok=True)
                    return {"ok": False, "error": "aceserver_container_not_found"}
                container.reload()
                if container.status == "running":
                    container.restart(timeout=10)
                else:
                    container.start()
                _write_state(0, config_name, serverconfig_b64, seasondefinition_b64,
                             auto_restart, http_port or int(os.environ.get("ACESERVER_HTTP_PORT", "8081")),
                             run_id=run_id, server_id=server_id)
                return {"ok": True, "pid": 0, "config": config_name, "run_id": run_id}
            except Exception as e:
                lcp.unlink(missing_ok=True)
                return {"ok": False, "error": str(e)}

        # native / docker
        exe       = Path(current_app.config["ACESERVER_EXE_PATH"])
        http_port = http_port or current_app.config.get("ACESERVER_HTTP_PORT", 8081)
        proc = _launch(exe, serverconfig_b64, seasondefinition_b64, server_id, config_name)
        if not proc:
            return {"ok": False, "error": "launch_failed"}
        _write_state(proc.pid, config_name, serverconfig_b64, seasondefinition_b64,
                     auto_restart, http_port, run_id=run_id, server_id=server_id)
        return {"ok": True, "pid": proc.pid, "config": config_name, "run_id": run_id}


def stop_server(server_id: int = 1) -> dict:
    with _rotation_lock(server_id):
        _crash_reset(server_id)
        _is_running_cache.pop(server_id, None)  # invalidate cache before state change
        if _DEPLOY_MODE == "docker_split":
            # Supprimer la config de lancement avant d'arrêter le container
            lcp    = _launch_config_path(server_id)
            launch = lcp.read_text(encoding="utf-8") if lcp.exists() else None
            lcp.unlink(missing_ok=True)
            try:
                container = _find_container(server_id)
                if container:
                    container.stop(timeout=10)
            except Exception as e:
                # Le serveur tourne toujours : garder son état, sinon le panel l'affichait arrêté
                log.warning("stop_server docker_split : %s", e)
                if launch is not None:
                    _atomic_write(lcp, launch)
                return {"ok": False, "error": "docker_stop_failed"}
            _clear_state(server_id)
            return {"ok": True, "error": None}

        # native / docker
        state  = _read_state(server_id)
        pid    = state.get("pid")
        killed = False
        if pid:
            try:
                proc = psutil.Process(pid)
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                    killed = True
                except psutil.TimeoutExpired:
                    log.warning("stop_server: SIGTERM timeout for PID %d, sending SIGKILL", pid)
                    try:
                        proc.kill()
                        proc.wait(timeout=5)
                        killed = True
                    except Exception as e:
                        log.error("stop_server: SIGKILL failed for PID %d: %s", pid, e)
            except psutil.NoSuchProcess:
                killed = True  # already gone
        if not killed:
            for proc in psutil.process_iter(["name", "pid", "cmdline"]):
                if _proc_matches(proc):
                    psutil.Process(proc.info["pid"]).terminate()
                    killed = True
                    break
        _clear_state(server_id)
        return {"ok": killed, "error": None if killed else "process_not_found"}


def set_auto_restart(enabled: bool, server_id: int = 1) -> dict:
    state = _read_state(server_id)
    if not state:
        return {"ok": False, "error": "server_not_running"}
    _set_auto_restart(enabled, server_id)
    return {"ok": True, "auto_restart": enabled}


# Au démarrage, le serveur de jeu recopie sa config dans son journal, mots de passe compris : la
# page Serveur (admin) ne doit pas montrer ceux que seule la page Paramètres (superadmin) gère.
_RE_LOG_PASSWORD = re.compile(r'("(?:admin|driver|spectator)_password"\s*:\s*)"[^"]+"')


def get_server_logs(lines: int = 100, server_id: int = 1) -> str:
    return _RE_LOG_PASSWORD.sub(r'\1"***"', _read_server_logs(lines, server_id))


def _read_server_logs(lines: int, server_id: int) -> str:
    if _DEPLOY_MODE == "docker_split":
        try:
            container = _get_aceserver_container(server_id)
            if not container:
                return ""
            raw = container.logs(tail=lines, timestamps=False)
            return raw.decode("utf-8", errors="replace")
        except Exception as e:
            log.debug("get_server_logs docker_split : %s", e)
            return ""

    lf = _log_file(server_id)
    if not lf.exists():
        return ""
    try:
        text = lf.read_text(encoding="utf-8", errors="replace")
        tail = text.strip().splitlines()[-lines:]
        return "\n".join(tail)
    except Exception:
        return ""


def _rotation_countdown_seconds(server_id: int, players: int | None) -> int | None:
    """Secondes avant le prochain changement de config par inactivité, ou None si
    non applicable (roulement/seuil désactivé, ou joueur(s) actuellement connecté(s)
    — le minuteur ne redémarre qu'une fois tout le monde reparti)."""
    if players != 0:
        return None
    try:
        from app.services.rotation_manager import get_rotation
        rot = get_rotation(server_id)
    except Exception:
        return None
    idle_minutes = rot.get("idle_timeout_minutes", 0)
    if not rot.get("enabled") or not idle_minutes:
        return None
    last_active = _get_server(server_id)["last_active_ts"]
    if last_active is None:
        return None
    elapsed = time.monotonic() - last_active
    return max(0, int(idle_minutes * 60 - elapsed))


def get_status(server_id: int = 1) -> dict:
    running = is_running(server_id)
    state   = _read_state(server_id)
    players = get_player_count(server_id) if running else None
    rotation_countdown = _rotation_countdown_seconds(server_id, players) if running else None
    return {
        "running":            running,
        "pid":                state.get("pid")               if running else None,
        "config":             state.get("config")            if running else None,
        "run_id":             state.get("run_id")            if running else None,
        "auto_restart":       state.get("auto_restart", False),
        "players":            players,
        "started_at":         state.get("started_at")        if running else None,
        "run_started_at":     (state.get("run_started_at") or state.get("started_at")) if running else None,
        "session_changed_at": state.get("session_changed_at") if running else None,
        "last_session_type":  state.get("last_session_type") if running else None,
        "rotation_countdown": rotation_countdown,
    }
