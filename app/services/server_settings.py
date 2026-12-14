"""Réglages propres à UN serveur de jeu.

Modèle validé le 14/12/2026 : **par serveur par défaut, propagation explicite**. Un réglage
n'existe plus qu'à un seul endroit — l'écran du serveur concerné — et le bouton « Propager »
recopie une valeur vers les autres serveurs quand c'est voulu. Fini l'écrasement silencieux
d'un réglage « ce serveur » par la valeur globale (défaut n° 1 du relevé de la phase 2).

Les clés sont celles des réglages globaux d'avant (SERVER_ADMIN_PASSWORD, ACCESS_CONTROL_ENABLED,
ACE_BOT_NAME…) pour que la lecture reste lisible et que le repli marche tout seul :

    valeur du serveur (table server_setting) → sinon valeur globale (os.environ) → sinon défaut

Le repli garde le comportement d'avant tant que la migration n'a pas semé les valeurs, et il
sert aussi aux lectures sans serveur connu (tâches de fond, pages qui ne parlent pas d'un serveur).
Aucune lecture ne lève : une base indisponible renvoie la valeur globale.
"""
import logging
import os

log = logging.getLogger(__name__)

# ── Les clés devenues propres à un serveur ────────────────────────────────────
# Config du jeu : étaient injectées dans la config de CHAQUE serveur (inject_server_settings).
SERVER_KEYS = ("SERVER_DRIVER_PASSWORD", "SERVER_ADMIN_PASSWORD",
               "SERVER_ENTRY_LIST_PATH", "SERVER_RESULTS_PATH")
# Qui peut entrer : le fichier d'engagés est maintenant écrit par serveur.
ACCESS_KEYS = ("ACCESS_CONTROL_ENABLED", "ACCESS_APPROVED_ONLY",
               "RATING_ENFORCE", "RATING_MIN_TO_JOIN", "RATING_MIN_RACES")
# Bot : il tournait déjà par serveur, seule sa configuration était commune.
BOT_KEYS = ("ACE_BOT_STEAM_ID", "ACE_BOT_CAR_MODEL", "ACE_BOT_IS_ADMIN", "ACE_BOT_NAME",
            "ACE_BOT_WELCOME_DELAY", "ACE_BOT_MSG_WELCOME", "ACE_BOT_MSG_DISCORD",
            "ACE_BOT_MSG_SITE")

PER_SERVER_KEYS = SERVER_KEYS + ACCESS_KEYS + BOT_KEYS

# Réglages dont une valeur vide est un choix (« pas de mot de passe », « pas de message ») :
# une ligne vide en base l'emporte alors sur la valeur globale, sinon on ne pourrait jamais
# retirer le mot de passe d'un seul serveur.
_EMPTY_IS_A_CHOICE = frozenset(PER_SERVER_KEYS)


def _rows(server_id: int) -> dict:
    """Les valeurs enregistrées pour ce serveur, {} si la base est indisponible."""
    try:
        from app.models import ServerSetting
        return {r.key: (r.value or "") for r in ServerSetting.query.filter_by(server_id=int(server_id)).all()
                if r.key in PER_SERVER_KEYS}
    except Exception as e:                       # hors contexte d'appli, table absente, base verrouillée
        log.debug("server_settings: lecture du serveur %s impossible (%s)", server_id, e)
        return {}


def stored(server_id: int) -> dict:
    """Uniquement ce qui est enregistré pour ce serveur (sans repli) — pour « Propager » et les écrans."""
    return _rows(server_id)


def get(server_id: int | None, key: str, default: str = "") -> str:
    """La valeur de ``key`` pour ce serveur : la sienne, sinon la globale, sinon ``default``."""
    if server_id is not None and key in PER_SERVER_KEYS:
        row = _rows(server_id)
        if key in row and (row[key] != "" or key in _EMPTY_IS_A_CHOICE):
            return row[key]
    return os.environ.get(key, default)


def get_bool(server_id: int | None, key: str, default: bool = False) -> bool:
    val = get(server_id, key, "true" if default else "false")
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def get_int(server_id: int | None, key: str, default: int = 0) -> int:
    try:
        return int(str(get(server_id, key, str(default))).strip())
    except (TypeError, ValueError):
        return default


def resolved(server_id: int | None) -> dict:
    """Les 17 réglages par serveur, valeurs effectives (repli global compris)."""
    return {k: get(server_id, k) for k in PER_SERVER_KEYS}


def overlay(server_id: int | None, base) -> dict:
    """``base`` (app.config, .env…) recouvert par les valeurs de CE serveur.
    Rendu pour les appelants qui passent déjà un dict de réglages (bot TCP, notifications)."""
    merged = dict(base)
    if server_id is None:
        return merged
    merged.update({k: v for k, v in _rows(server_id).items()})
    return merged


def set_many(server_id: int, values: dict) -> int:
    """Enregistre des réglages pour ce serveur. Une valeur ``None`` retire la ligne (retour au
    réglage global). Retourne le nombre de lignes touchées. Ne commite pas : l'appelant décide."""
    from app.models import ServerSetting
    from app.services.database import db
    touched = 0
    for key, val in values.items():
        if key not in PER_SERVER_KEYS:
            log.warning("server_settings: clé refusée %r (pas un réglage par serveur)", key)
            continue
        row = db.session.get(ServerSetting, {"server_id": int(server_id), "key": key})
        if val is None:
            if row is not None:
                db.session.delete(row)
                touched += 1
            continue
        val = "" if val is False else ("true" if val is True else str(val))
        if row is None:
            db.session.add(ServerSetting(server_id=int(server_id), key=key, value=val))
            touched += 1
        elif (row.value or "") != val:
            row.value = val
            touched += 1
    return touched


def propagate(source_id: int, target_ids, keys=None) -> int:
    """Recopie les réglages de ``source_id`` vers ``target_ids`` (bouton « Propager »).
    ``keys`` None = tous les réglages par serveur. Retourne le nombre de serveurs modifiés."""
    keys = tuple(k for k in (keys or PER_SERVER_KEYS) if k in PER_SERVER_KEYS)
    if not keys:
        return 0
    values = {k: get(source_id, k) for k in keys}      # valeur EFFECTIVE : ce que voit l'admin
    changed = 0
    for tid in target_ids:
        if int(tid) == int(source_id):
            continue
        if set_many(int(tid), values):
            changed += 1
    return changed


def seed_from_globals(db) -> int:
    """Migration : donne à chaque serveur sans valeur propre la valeur globale d'aujourd'hui, pour
    que le passage au modèle par serveur ne change rien de visible. Retourne le nombre de lignes
    créées. Un serveur créé plus tard n'a pas de ligne : il suit le global par le repli, puis on
    lui propage ce qu'on veut."""
    from app.models import Server, ServerSetting
    created = 0
    try:
        servers = Server.query.all()
        if not servers:
            return 0
        existing = {(r.server_id, r.key) for r in ServerSetting.query.all()}
        for srv in servers:
            for key in PER_SERVER_KEYS:
                if (srv.id, key) in existing:
                    continue
                val = os.environ.get(key)
                if val is None:                  # rien de global : le défaut du code fait l'affaire
                    continue
                db.session.add(ServerSetting(server_id=srv.id, key=key, value=str(val)))
                created += 1
        if created:
            db.session.commit()
            log.info("Migration : %d réglage(s) global/aux recopié(s) par serveur", created)
    except Exception as e:
        db.session.rollback()
        log.warning("server_settings.seed_from_globals ignoré : %s", e)
    return created
