"""Tout ce qui dépend du jeu ou des journaux du serveur, regroupé ici : c'est le seul fichier à revoir à chaque version d'EVO.

À vérifier à la 0.10 (freeroam) : format du nom de voiture lu par l'agent, présence des joueurs dans les journaux,
commandes console qui marchent en freeroam (elles visent le NUMÉRO de voiture, pas le Steam ID).
Vu le 09/12 sur le serveur 0.10 : « Car [carId] #n for driver Nom [steamid] » existe toujours → présence et numéro OK.
"""

import re

_CAR_RE = re.compile(r"[^a-z0-9_\-]")


def car_key(raw: str | None) -> str:
    """nom de voiture normalisé : l'agent envoie le modèle brut de la mémoire partagée ; le catalogue utilise la même clé."""
    return _CAR_RE.sub("", (raw or "").strip().lower())[:64]


MODDED = "moddedcar"   # le jeu publie toutes les voitures de mods sous le nom « Modded Car »


def real_car(steam_id: str, key: str) -> str:
    """voiture de mod : le vrai modèle est lu dans le journal du serveur (« connected on car hdc_bmw_e46_01 ») ; sinon la clé inchangée.
    0.10 (09/12/2026) : cette ligne n'existe plus, aucune ligne du journal ne donne la voiture → une voiture de mod reste « moddedcar ».
    Piste : le fichier de résultats (results_path) relie carId et voiture en fin de séance (essais T3/T4)."""
    srv = server_of(steam_id) if key == MODDED else None
    if srv is None:
        return key
    from app.services import ace_tcp_client as tcp
    return car_key((tcp._get_client(srv).get("sid_car_raw") or {}).get(steam_id)) or key


def connected_steam_ids(servers) -> set[str]:
    """Steam ID présents sur l'un de ces serveurs d'après le suivi des journaux (thread du bot : exige ACE_BOT_STEAM_ID)."""
    from app.services import ace_tcp_client as tcp
    out: set[str] = set()
    with tcp._clients_lock:
        clients = [c for i, c in tcp._clients.items() if i in servers]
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


def set_ballast(steam_id: str, kg: int) -> bool:
    """lest du joueur par la console admin (« \\ballast n° kg », -100 à 100) ; False si sa voiture est introuvable ou l'envoi échoue.
    Non validé avec le vrai jeu au 05/12 (essais du 13/10 : « unable to find car number » avec des clients de test)."""
    cn = car_number(steam_id)
    if cn is None:
        return False
    from app.services import ace_tcp_client as tcp
    sent, _err = tcp.send_admin_command(f"\\ballast {cn[1]} {max(-100, min(100, int(kg)))}", cn[0])
    return bool(sent)


def server_of(steam_id: str) -> int | None:
    """serveur où le joueur est vu dans les journaux (zones propres à un serveur) ; None si inconnu."""
    from app.services import ace_tcp_client as tcp
    with tcp._clients_lock:
        items = list(tcp._clients.items())
    for sid, c in items:
        if steam_id in {str(s) for s in (c.get("join_times") or {})}:
            return sid
    return None
