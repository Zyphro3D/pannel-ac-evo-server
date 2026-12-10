"""Règles RP : événements du moteur → effets à appliquer (amende, débit, message, annulation de mission).

Pur : l'application en base (grand livre, amendes, boîte de réception) se fait dans economy.py.
Les montants sont des entiers dans la monnaie du serveur ; les barèmes viennent de la configuration du propriétaire (DEFAULTS sinon).
"""

from __future__ import annotations

DEFAULTS = {
    "fuel_price": 2,                 # par litre
    "repair_base": 100,              # remise à neuf au garage : forfait…
    "repair_per_damage": 1000,       # … + somme des dégâts (0 à 5) × ce prix
    "tow_jump": 1,                   # 1 = saut sans dégâts facturé aussi, 0 = non (à couper si un changement de session du serveur facture tout le monde)
    "tow_fee": 200,                  # dépannage (saut voulu ou remise à neuf hors garage) : forfait + prix du garage
    "speeding_per_kmh": 10,          # amende : forfait de la tranche + ce prix par km/h de dépassement (demande du 06/12)
    "speeding": [[20, 90, 1], [50, 300, 3], [9999, 900, 6]],  # [dépassement max km/h, amende, points]
    "unowned_grace_s": 120,          # voiture qui n'est pas au joueur : avertissement après…
    "unowned_fine_s": 600,           # … puis amende après…
    "unowned_fine": 500,
    "unowned_repeat_s": 3600,        # … et de nouveau toutes les heures
    "start_budget": 10000,           # versé une fois à l'ouverture du compte : de quoi acheter une voiture de base (catalogue.py)
    "mission_pct": 100,              # prime des missions, en pourcentage du barème de missions.py
    "earn_cap_hour": 20000,          # gains plafonnés par heure glissante (anti-abus)
    "licence_points": 12,
    "toll_price": 25,                # péage (zone « toll ») si la zone ne fixe pas son prix
    "stamp_reward": 200,             # passeport Eifel : prime par nouveau tampon…
    "passport_bonus": 5000,          # … et bonus quand tous les lieux sont tamponnés
    "police_fine_max": 1000,         # amende maximale qu'un policier peut donner
    "police_range_m": 50,            # le policier doit être à moins de… du joueur
    "police_arrest_fine": 500,       # poursuite terminée par une arrestation
    "police_flee_fine": 1000,        # délit de fuite : saut de position (stand, reconnexion, autre voiture) pendant une poursuite…
    "police_flee_points": 3,         # … et points retirés
    "insurance_premium": 300,        # assurance : prime payée d'avance (0 = pas d'assurance sur le serveur)…
    "insurance_days": 7,             # … pour tant de jours…
    "insurance_cover_pct": 80,       # … et part des réparations et dépannages qu'elle paie (les amendes jamais)
    "rental_pct": 5,                 # location : prix = ce pourcentage du prix de vente (0 = pas de location)…
    "rental_hours": 2,               # … pour tant d'heures ; ensuite la voiture redevient « pas à toi »
    "credit_days": 14,               # crédit auto : délai pour tout rembourser (0 = pas de crédit), ensuite voiture gagée…
    "credit_down_pct": 20,           # … apport payé à l'achat, en pourcentage du prix…
    "credit_rate_pct": 10,           # … coût du crédit, ajouté une fois au reste dû…
    "credit_share_pct": 30,          # … et part des gains de mission prélevée jusqu'au solde
    "season_days": 30,               # saisons : durée (0 = pas de saisons) ; classement sur l'argent gagné (missions, passeport)…
    "season_prize_1": 15000,         # … primes du podium à la clôture…
    "season_prize_2": 8000,
    "season_prize_3": 4000,
    "season_reset_points": 1,        # … et 1 = permis rendu à tous au début de la saison suivante, 0 = non
    "cargo_ballast_kg": 0,           # colis lourd : lest posé par la console pendant la livraison (0 = coupé ; à régler après essai réel)…
    "cargo_share_pct": 30,           # … part des livraisons proposées en colis lourd…
    "cargo_bonus_pct": 50,           # … prime en plus…
    "cargo_ballast_add": 0,          # … et 0 = la commande fixe le lest (retrait par 0), 1 = elle l'ajoute (retrait par −kg)
}


def config(overrides: dict | None = None) -> dict:
    c = dict(DEFAULTS)
    for k, v in (overrides or {}).items():
        if k in DEFAULTS:
            c[k] = v
    return c


def _sans_mot(name: str, *mots: str) -> str:
    """« Péage Touristenfahrten » → « Touristenfahrten » : le message dit déjà « Péage {place} »."""
    tete, _, reste = (name or "").partition(" ")
    return reste if reste and tete.lower() in mots else name


def repair_price(before: float, cfg: dict) -> int:
    """remise à neuf au garage : forfait + dégâts effacés (en zones, suspension comprise) × prix."""
    return round(cfg["repair_base"] + before * cfg["repair_per_damage"])


def insured_share(amount: int, cfg: dict) -> tuple[int, int]:
    """(part du joueur, part de l'assurance) pour une réparation ou un dépannage d'un joueur assuré."""
    pct = max(0, min(100, int(cfg["insurance_cover_pct"])))
    covered = int(amount) * pct // 100
    return int(amount) - covered, covered


def speeding_fine(over: float, cfg: dict) -> tuple[int, int]:
    """amende et points pour un dépassement de « over » km/h (tolérance déjà retirée par le radar)."""
    per_kmh = float(cfg["speeding_per_kmh"]) * max(0.0, over)
    for limit, amount, points in cfg["speeding"]:
        if over <= limit:
            return round(amount + per_kmh), int(points)
    amount, points = cfg["speeding"][-1][1:]
    return round(amount + per_kmh), int(points)


class PlayerRules:
    """état des règles pour un joueur (voiture non possédée, cumul des gains)."""

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or config()
        self.unowned_since: float | None = None
        self.unowned_warned = False
        self.unowned_fined_at: float | None = None
        self.earned: list[tuple[float, int]] = []

    def owned_ok(self, car: str | None, owned: set[str], enforce: bool) -> bool:
        return not enforce or (bool(car) and car in owned)  # voiture inconnue (champ vide) = pas à lui

    def on_events(self, events: list[dict], zones: dict, car: str | None, owned: set[str],
                  enforce_ownership: bool, now: float) -> list[dict]:
        """effets déclenchés par un lot d'événements ; zones = {id: Zone}."""
        cfg, out = self.cfg, []
        for e in events:
            kind = e["type"]
            if kind == "speeding":
                zn = zones.get(e["zone"])
                tol = float(zn.params.get("tolerance", 5)) if zn else 5.0
                over = e["speed"] - e["limit"] - tol
                amount, points = speeding_fine(over, cfg)
                out.append(dict(kind="fine", amount=amount, points=points, reason="speeding",
                                params=dict(speed=e["speed"], limit=e["limit"], place=zn.name if zn else ""),
                                x=e.get("x"), z=e.get("z")))
            elif kind == "refuel":
                zn = zones.get(e["zone"])
                price = float((zn.params.get("price") if zn else None) or cfg["fuel_price"])
                amount = max(1, round(e["litres"] * price))
                out.append(dict(kind="debit", amount=amount, reason="fuel",
                                params=dict(litres=round(e["litres"]), place=zn.name if zn else "")))
            elif kind == "repair":
                out.append(dict(kind="debit", amount=repair_price(e["before"], cfg), reason="repair", params={}))
            elif kind == "tow":
                # dépannage = forfait + ce qu'aurait coûté le garage : jamais moins cher que d'y aller (décision du 05/12)
                if e["before"] > 0 or cfg["tow_jump"]:
                    amount = int(cfg["tow_fee"]) + (repair_price(e["before"], cfg) if e["before"] > 0 else 0)
                    out.append(dict(kind="debit", amount=amount, reason="tow", params={}))
                out.append(dict(kind="cancel_missions", reason="reset"))
            elif kind == "jump":
                out.append(dict(kind="cancel_missions", reason="jump"))
            elif kind == "zone_enter":
                zn = zones.get(e["zone"])
                if zn and zn.kind == "toll":
                    price = int((zn.params.get("price") if zn.params.get("price") is not None else None) or cfg["toll_price"])
                    if price > 0:
                        out.append(dict(kind="debit", amount=price, reason="toll", params=dict(place=_sans_mot(zn.name, "péage", "toll"))))
        out += self._ownership(car, owned, enforce_ownership, now)
        return out

    def _ownership(self, car, owned, enforce, now) -> list[dict]:
        cfg = self.cfg
        if self.owned_ok(car, owned, enforce):
            self.unowned_since, self.unowned_warned = None, False
            return []
        if self.unowned_since is None:
            self.unowned_since = now
        held = now - self.unowned_since
        out = []
        if not self.unowned_warned and held >= cfg["unowned_grace_s"]:
            self.unowned_warned = True
            out.append(dict(kind="message", key="unowned_warn", params=dict(car=car), spoken=True))
        due = (self.unowned_fined_at is None and held >= cfg["unowned_fine_s"]) or \
              (self.unowned_fined_at is not None and now - self.unowned_fined_at >= cfg["unowned_repeat_s"])
        if due:
            self.unowned_fined_at = now
            out.append(dict(kind="fine", amount=int(cfg["unowned_fine"]), points=0, reason="unowned",
                            params=dict(car=car)))
        return out

    def may_earn(self, amount: int, now: float) -> int:
        """part d'un gain autorisée par le plafond horaire (le reste est perdu)."""
        self.earned = [(t, a) for t, a in self.earned if now - t < 3600]
        room = max(0, int(self.cfg["earn_cap_hour"]) - sum(a for _, a in self.earned))
        got = min(room, amount)
        if got:
            self.earned.append((now, got))
        return got
