"""Module RP (jeu de rôle sur le freeroam) : économie, métiers, permis et amendes par-dessus le jeu, sans rien modifier dans ses fichiers.

Sources : la télémétrie envoyée par l'agent du joueur (ZCoach, mode RP gratuit), les journaux du serveur et la console d'administration.
Tout est désactivé tant que RP_ENABLED n'est pas vrai. Cadrage : docs internes « RP Eifel ».

Découpage :
- engine.py   : échantillons d'un joueur → événements (zones, arrêts, excès de vitesse, plein, remise à neuf, saut de position…). Pur.
- rules.py    : événements → effets (amende, débit, avertissement). Pur.
- missions.py : métiers (livreur, taxi) : proposition, acceptation en entrant dans la zone de départ, réussite, échec. Pur.
- adapters.py : tout ce qui dépend du format du jeu (à revoir à chaque version d'EVO).
"""


def enabled() -> bool:
    """le RP n'existe que si le propriétaire l'a activé (variable RP_ENABLED)."""
    import os
    return os.environ.get("RP_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")
