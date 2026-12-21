#!/usr/bin/env python3
"""Mot de passe administrateur perdu : lecture des comptes et remise à zéro depuis la machine.

À lancer sur la machine du panel, donc là où seul l'exploitant a la main — aucune route web ne
fait ça, pour qu'une remise à zéro ne puisse pas venir d'Internet.

    python3 mot-de-passe.py --lister
    python3 mot-de-passe.py superadmin              # génère un mot de passe et l'affiche
    python3 mot-de-passe.py superadmin --mot-de-passe "celui que je veux"

En Docker :

    docker compose exec panel python3 mot-de-passe.py superadmin
"""
import argparse
import os
import secrets
import sys

os.environ.setdefault("PANEL_DISABLE_MAINTENANCE", "1")   # pas de tâches de fond pour un utilitaire


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("utilisateur", nargs="?", help="identifiant du compte à réinitialiser")
    ap.add_argument("--mot-de-passe", dest="mdp", default="",
                    help="mot de passe à poser (par défaut : généré et affiché)")
    ap.add_argument("--lister", action="store_true", help="liste les comptes et sort")
    args = ap.parse_args()

    from app import create_app
    from app.models import AdminAccount
    from app.services.database import db
    from app.services import premier_acces

    app = create_app()
    with app.app_context():
        comptes = AdminAccount.query.order_by(AdminAccount.id).all()
        if args.lister or not args.utilisateur:
            for c in comptes:
                print(f"{c.username:20} {c.role:12} {'actif' if c.is_active else 'désactivé'}")
            if not args.utilisateur and not args.lister:
                print("\nIndiquez un identifiant pour réinitialiser son mot de passe.",
                      file=sys.stderr)
                return 2
            return 0

        acc = AdminAccount.query.filter_by(username=args.utilisateur).first()
        if acc is None:
            print(f"Aucun compte '{args.utilisateur}'. Comptes existants : "
                  + ", ".join(c.username for c in comptes), file=sys.stderr)
            return 1

        mdp = args.mdp or secrets.token_urlsafe(12)
        acc.set_password(mdp)        # change le jeton de session : ses sessions ouvertes tombent
        if not acc.is_active:
            acc.is_active = True     # un compte désactivé resterait inutilisable après la remise à zéro
        db.session.commit()
        premier_acces.oublier(acc.username)
        print(f"Mot de passe de '{acc.username}' remplacé.")
        if not args.mdp:
            print(f"Nouveau mot de passe : {mdp}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
