"""Accès aux serveurs RP : un joueur qui n'est pas en règle (ZCoach éteint, voiture pas à lui…) est prévenu dans le tchat du jeu,
puis expulsé s'il n'a rien changé à la fin du délai.

Seuls les serveurs cochés dans l'onglet Accès sont concernés : un serveur de course du même panneau n'est jamais touché.
Messages sans accents ni emojis (tchat du jeu), en français si le compte RP est en français, sinon en anglais.
"""
import json
import logging
import threading
import time
from collections import deque

log = logging.getLogger(__name__)

KEY = "rp_access"
DEFAULTS = {"zcoach": True, "car": True, "licence": False, "frozen": False, "staff": False, "grace_s": 30}
GRACE_MIN, GRACE_MAX = 30, 1800
TICK_S = 10
ALIVE_S = 90.0      # ZCoach se signale toutes les 2 à 15 s, et jusqu'à 60 s après une coupure réseau
FRESH_S = 20.0      # voiture jugée seulement sur une télémétrie récente
KICK_TRIES = 3
RECIDIVE_S = 1800  # expulsé puis revenu toujours en faute avant ce délai : expulsé sans nouveau délai
TO_PIT_S = 15      # pendant le délai, renvoi au stand à ce rythme : le serveur ne dit pas si la voiture roule
                   # (jamais en freeroam : \to_pit accepté mais sans effet, essai T12 bis du 10/12)

_watch: dict[tuple[int, str], dict] = {}
_kicked: dict[tuple[int, str], float] = {}   # dernière expulsion par serveur et joueur (horloge monotone)
history: deque = deque(maxlen=50)   # dernières expulsions, pour l'onglet Accès (le journal du panneau les garde aussi)
_started = threading.Lock()

CHAT = {
    "en": {
        "zcoach": "{name}: this server is RP only. Start ZCoach and turn RP on (link it once on {site}) or you will be kicked in {delay}.",
        "car": "{name}: this car is not yours. Come back with your own car or get one in ZCoach, or you will be kicked in {delay}.",
        "licence": "{name}: your RP licence is suspended. You will be kicked in {delay}.",
        "frozen": "{name}: your RP account is frozen by the staff. You will be kicked in {delay}.",
        "kick": "{name}: kicked ({why}).",
        "why": {"zcoach": "ZCoach RP is off", "car": "car not owned", "licence": "licence suspended", "frozen": "account frozen"},
    },
    "fr": {
        "zcoach": "{name} : serveur RP. Allume ZCoach et active le RP (liaison sur {site}), sinon kick dans {delay}.",
        "car": "{name} : cette voiture n'est pas a toi. Reviens avec la tienne ou prends-en une dans ZCoach, sinon kick dans {delay}.",
        "licence": "{name} : ton permis RP est suspendu. Kick dans {delay}.",
        "frozen": "{name} : ton compte RP est bloque par le staff. Kick dans {delay}.",
        "kick": "{name} : kick ({why}).",
        "why": {"zcoach": "ZCoach RP eteint", "car": "voiture pas a toi", "licence": "permis suspendu", "frozen": "compte bloque"},
    },
}


def settings() -> dict:
    from app.services import panel_state
    try:
        raw = json.loads(panel_state.get(KEY) or "{}")
    except (ValueError, TypeError):
        raw = {}
    return _clean(raw if isinstance(raw, dict) else {}, dict(DEFAULTS, servers=[]))


def _clean(raw: dict, base: dict) -> dict:
    out = dict(base)
    for k, d in DEFAULTS.items():
        v = raw.get(k)
        if isinstance(d, bool):
            if isinstance(v, bool):
                out[k] = v
        elif isinstance(v, int) and not isinstance(v, bool):
            out[k] = max(GRACE_MIN, min(GRACE_MAX, v))
    if isinstance(raw.get("servers"), list):
        out["servers"] = sorted({v for v in raw["servers"] if isinstance(v, int) and not isinstance(v, bool)})
    return out


def save(values: dict) -> dict:
    from app.models import Server
    from app.services import panel_state
    cfg = _clean(values, settings())
    known = {s.id for s in Server.query.all()}
    cfg["servers"] = [i for i in cfg["servers"] if i in known]
    panel_state.set(KEY, json.dumps(cfg))
    return cfg


def _fault(sid: str, cfg: dict, previous: str | None) -> str | None:
    """ce qui n'est pas en règle chez ce joueur, ou None."""
    from app.models import AdminAccount
    from . import economy, live
    if not cfg["staff"] and AdminAccount.query.filter_by(steam_id=sid, is_active=True).first() is not None:
        return None
    p = economy.player(sid)
    if cfg["frozen"] and p is not None and p.frozen:
        return "frozen"
    if cfg["licence"] and p is not None and p.points <= 0:
        return "licence"
    if not live.is_alive(sid, ALIVE_S) or p is None or not p.consented():
        return "zcoach" if cfg["zcoach"] else None
    if cfg["car"] and economy.enforce_ownership():
        car = live.current_car(sid, FRESH_S)
        if not car:
            return "car" if previous == "car" else None   # en pause : le compte à rebours déjà lancé continue
        owned = economy.owned_keys(sid)
        # une voiture absente de la concession (mod, nom changé par une mise à jour du jeu) n'expulse personne ;
        # un joueur sans voiture doit avoir de quoi en prendre une
        if car not in owned and economy.on_catalogue(car) and (owned or economy.can_get_car(sid)):
            return "car"
    return None


def _say(bot, server_id: int, sid: str, key: str, name: str, **kw) -> None:
    from . import economy
    p = economy.player(sid)
    t = CHAT["fr" if p is not None and (p.lang or "fr") == "fr" else "en"]
    if key == "kick":
        kw["why"] = t["why"][kw["why"]]
    bot.send_chat(t[key].format(name=name, **kw), server_id)


def check_server(server_id: int, cfg: dict) -> None:
    """un passage sur un serveur RP (dans un contexte d'application)."""
    from app.services import ace_tcp_client as bot
    from . import live
    c = bot._get_client(server_id)
    with c["lb_lock"]:
        present = {str(s): t for s, t in c["join_times"].items() if str(s) != str(c.get("steam_id") or "")}
        names = {s: str(c["leaderboard"].get(s, {}).get("name") or s) for s in present}
        nums = {s: str(c["leaderboard"].get(s, {}).get("num") or "") for s in present}
        # un numéro repris par un autre joueur ne doit jamais faire expulser le nouveau
        nums = {s: n for s, n in nums.items() if n and str(c["num_to_sid"].get(n)) == s}
    for k in [k for k in _watch if k[0] == server_id and k[1] not in present]:
        del _watch[k]
    now = time.monotonic()
    alive = {s for s in present if live.is_alive(s, ALIVE_S)}
    for s, joined in present.items():
        w = _watch.get((server_id, s))
        if w is None or w["joined"] != joined:
            w = _watch[(server_id, s)] = dict(joined=joined, reason=None, since=now, tries=0, was_alive=False, pitted=None)
        w["was_alive"] = w["was_alive"] or s in alive
    # plus aucun ZCoach ne répond alors que plusieurs joueurs étaient en règle : le panneau est coupé d'Internet, pas les joueurs en faute
    outage = not alive and sum(_watch[(server_id, s)]["was_alive"] for s in present) >= 2

    for s, joined in present.items():
        w = _watch[(server_id, s)]
        if time.time() - joined < max(0, c.get("welcome_delay", 20)) + 3:
            continue   # comme l'accueil : le joueur doit avoir le tchat sous les yeux
        reason = _fault(s, cfg, w["reason"])
        if reason == "zcoach" and outage:
            reason = None
        if reason != w["reason"]:
            w.update(reason=reason, since=now, tries=0, pitted=None)
            if reason and now - _kicked.get((server_id, s), now - RECIDIVE_S) < RECIDIVE_S:
                w.update(since=now - cfg["grace_s"], pitted=now)   # récidiviste : déjà prévenu avant son expulsion
            elif reason:
                site = (c.get("welcome_site") or "the panel").replace("https://", "").rstrip("/")
                _say(bot, server_id, s, reason, names[s], delay=_delay(cfg["grace_s"]), site=site + "/rp")
                _to_pit(bot, server_id, s, nums, w, now)
                continue
            else:
                continue
        if reason and not w["tries"] and now - w["pitted"] >= TO_PIT_S:
            _to_pit(bot, server_id, s, nums, w, now)
        if not reason or now - w["since"] < cfg["grace_s"] + 60 * w["tries"] or w["tries"] >= KICK_TRIES:
            continue
        w["tries"] += 1
        if s not in nums:
            log.warning("rp.guard: numéro de voiture inconnu pour %s, expulsion impossible", s)
            continue
        if w["tries"] == 1:
            _kicked[(server_id, s)] = now
            _say(bot, server_id, s, "kick", names[s], why=reason)
        sent, err = bot.send_admin_command(f"\\kick {nums[s]}", server_id)
        log.info("rp.guard: expulsion de %s (#%s, %s, essai %d) envoyée=%s %s", s, nums[s], reason, w["tries"], sent, err or "")
        history.appendleft(dict(at=int(time.time()), name=names[s], reason=reason, server_id=server_id, sent=bool(sent), tries=w["tries"]))


def _delay(seconds: int) -> str:
    return "%d s" % seconds if seconds < 60 else "%d min" % max(1, round(seconds / 60))


def _is_freeroam(server_id: int) -> bool:
    """session freeroam en cours : le jeu ignore \\to_pit (pas de voie des stands sur la carte libre)."""
    try:
        from app.services.config_builder import FREEROAM_TYPE
        from app.services.process_manager import _read_state
        from app.services.server_config import load_config_by_name
        cfg = load_config_by_name(_read_state(server_id).get("config", "")) or {}
        return cfg.get("Event", {}).get("SelectedSessionTypeValue") == FREEROAM_TYPE
    except Exception:   # config illisible : on garde le renvoi, sans effet au pire
        return False


def _to_pit(bot, server_id: int, sid: str, nums: dict, w: dict, now: float) -> None:
    """pas en règle : gardé au stand pendant le délai, il ne peut rien casser en attendant (commande admin du jeu)."""
    w["pitted"] = now
    if _is_freeroam(server_id):
        return
    if sid in nums:
        sent, err = bot.send_admin_command(f"\\to_pit {nums[sid]}", server_id)
        log.info("rp.guard: %s (#%s) renvoyé au stand envoyé=%s %s", sid, nums[sid], sent, err or "")


def tick() -> None:
    cfg = settings()
    now = time.monotonic()
    for k in [k for k, t in _kicked.items() if now - t >= RECIDIVE_S]:
        del _kicked[k]
    for k in [k for k in _watch if k[0] not in cfg["servers"]]:
        del _watch[k]
    for server_id in cfg["servers"]:
        check_server(server_id, cfg)


def _loop() -> None:
    from app.services import ace_tcp_client as bot
    while True:
        time.sleep(TICK_S)
        if bot._flask_app is None:
            continue
        try:
            with bot._flask_app.app_context():
                tick()
        except Exception as e:
            log.error("rp.guard: %s", e)


def start() -> None:
    """lancé avec le bot du jeu ; un seul fil par panneau."""
    from . import enabled
    if enabled() and _started.acquire(blocking=False):
        threading.Thread(target=_loop, name="rp-guard", daemon=True).start()
