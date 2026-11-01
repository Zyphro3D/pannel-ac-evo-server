"""Tout ce qui dépend du jeu ou des journaux du serveur, regroupé ici : c'est le seul fichier à revoir à chaque version d'EVO.

À vérifier à la 0.10 (freeroam) : format du nom de voiture lu par l'agent, présence des joueurs dans les journaux,
commandes console qui marchent en freeroam (elles visent le NUMÉRO de voiture, pas le Steam ID).
"""

import re

_CAR_RE = re.compile(r"[^a-z0-9_\-]")


def car_key(raw: str | None) -> str:
    """nom de voiture normalisé : l'agent envoie le modèle brut de la mémoire partagée ; le catalogue utilise la même clé."""
    return _CAR_RE.sub("", (raw or "").strip().lower())[:64]


def connected_steam_ids() -> set[str]:
    """Steam ID présents sur un serveur d'après le suivi des journaux (thread du bot : exige ACE_BOT_STEAM_ID)."""
    from app.services import ace_tcp_client as tcp
    out: set[str] = set()
    with tcp._clients_lock:
        clients = list(tcp._clients.values())
    for c in clients:
        out.update(str(s) for s in (c.get("join_times") or {}))
    return out


def log_tracking_active() -> bool:
    """vrai si au moins un serveur est suivi en direct ; sinon la présence ne peut pas être vérifiée."""
    from app.services import ace_tcp_client as tcp
    with tcp._clients_lock:
        return any(c.get("running") for c in tcp._clients.values())


def car_number(steam_id: str) -> tuple[int, int] | None:
    """(serveur, numéro de voiture) du joueur, pour viser une commande console."""
    from app.services import ace_tcp_client as tcp
    with tcp._clients_lock:
        items = list(tcp._clients.items())
    for sid, c in items:
        for num, s in (c.get("num_to_sid") or {}).items():
            if str(s) == steam_id:
                return sid, int(num)
    return None


def server_of(steam_id: str) -> int | None:
    """serveur où le joueur est vu dans les journaux (zones propres à un serveur) ; None si inconnu."""
    from app.services import ace_tcp_client as tcp
    with tcp._clients_lock:
        items = list(tcp._clients.items())
    for sid, c in items:
        if steam_id in {str(s) for s in (c.get("join_times") or {})}:
            return sid
    return None
