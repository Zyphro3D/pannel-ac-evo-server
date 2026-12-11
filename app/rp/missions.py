"""Métiers RP du premier lot : livreur et taxi.

Pur. Le joueur se déclare disponible ; une mission lui est proposée (départ et arrivée choisis parmi les zones du serveur) ;
elle démarre quand il s'ARRÊTE dans la zone de départ (aucun clic en roulant) et réussit quand il s'arrête dans la zone d'arrivée
avant le délai. La prime baisse avec les chocs (colis abîmé) et les à-coups (confort du client).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from .engine import Zone

KINDS = ("delivery", "taxi")
MAX_OFFERS = 3   # tableau d'offres au choix (demande du 11/12/2026)
MAX_ACTIVE = 2   # livraisons menées en même temps ; une course de taxi se fait seule
HEAVY = "heavy"  # livraison avec lest (colis lourd) : mêmes zones et mêmes barèmes que « delivery »
DEFAULTS = {
    "base": {"delivery": 600, "taxi": 500},
    "per_km": {"delivery": 300, "taxi": 350},
    "avg_kmh": 55.0,          # vitesse moyenne attendue pour fixer le délai
    "slack": 1.6,             # marge sur ce délai
    "min_km": 0.5,            # trajet minimal entre départ et arrivée
    "offer_ttl_s": 600,       # une offre non prise expire
    "shock_cut": 0.15,        # part de la prime perdue par choc
    "harsh_cut": {"delivery": 0.02, "taxi": 0.05},
    "floor": {"delivery": 0.0, "taxi": 0.3},  # le taxi est toujours un peu payé s'il arrive
}


def km(a: Zone, b: Zone) -> float:
    return math.hypot(a.x - b.x, a.z - b.z) / 1000.0


def plan(kind: str, zones: list[Zone], rng: random.Random | None = None, cfg: dict | None = None):
    """choisit départ, arrivée, prime et délai ; None s'il n'existe pas de trajet possible."""
    cfg = cfg or DEFAULTS
    rng = rng or random.Random()
    starts = [z for z in zones if z.kind == "pickup" and kind in z.params.get("jobs", KINDS)]
    ends = [z for z in zones if z.kind == "dropoff" and kind in z.params.get("jobs", KINDS)]
    # distance entre les BORDS des zones : deux zones qui se touchent ne font pas un trajet (un seul arrêt validerait tout)
    pairs = [(a, b) for a in starts for b in ends if a.id != b.id and km(a, b) - (a.r + b.r) / 1000.0 >= cfg["min_km"]]
    if not pairs:
        return None
    a, b = rng.choice(pairs)
    d = km(a, b)
    reward = round(cfg["base"][kind] + cfg["per_km"][kind] * d)
    deadline = round(d / cfg["avg_kmh"] * 3600 * cfg["slack"] + 60)
    return a, b, reward, deadline


@dataclass
class Mission:
    id: int
    kind: str
    pickup: Zone
    dropoff: Zone
    reward: int
    deadline_s: int
    offered_at: float
    state: str = "offered"            # offered, accepted (choisie, n'expire plus), active, done, failed, cancelled, expired, refused
    started_at: float | None = None
    shocks: int = 0
    harsh: int = 0
    cfg: dict = field(default_factory=lambda: DEFAULTS)

    @property
    def job(self) -> str:
        """métier pour les barèmes : un colis lourd est une livraison."""
        return "delivery" if self.kind == HEAVY else self.kind

    def min_s(self) -> float:
        """durée minimale réaliste du trajet (à VMAX) : arriver avant est impossible sans tricher."""
        from .engine import VMAX_KMH
        return max(0.0, km(self.pickup, self.dropoff) * 1000 - self.pickup.r - self.dropoff.r) / (VMAX_KMH / 3.6)

    def payout(self) -> int:
        cfg = self.cfg
        f = 1.0 - cfg["shock_cut"] * self.shocks - cfg["harsh_cut"][self.job] * self.harsh
        return round(self.reward * max(cfg["floor"][self.job], min(1.0, f)))

    def on_events(self, events: list[dict], now: float, can_start: bool | None = True, auto: bool = True) -> list[dict]:
        """effets (start, done, failed, expired, busy) déclenchés par les événements du moteur.
        can_start : faux si le joueur ne peut pas en prendre une de plus (déjà MAX_ACTIVE, ou un taxi en cours).
        auto : faux si le joueur accepte lui-même ses missions (réglage de ZCoach) : une offre non acceptée ne démarre pas au départ."""
        out = []
        if self.state == "offered" and now - self.offered_at > self.cfg["offer_ttl_s"]:
            self.state = "expired"
            return [dict(kind="mission_expired", mission=self.id)]
        if self.state == "active" and now - self.started_at > self.deadline_s:
            self.state = "failed"
            return [dict(kind="mission_failed", mission=self.id, reason="late")]
        for e in events:
            t = e["type"]
            if (self.state == "accepted" or (self.state == "offered" and auto)) and t == "stop" and e["zone"] == self.pickup.id:
                if can_start is None:      # une autre offre vient de démarrer à cet arrêt : celle-ci attend, sans message
                    continue
                if not can_start:
                    out.append(dict(kind="mission_busy", mission=self.id))
                    continue
                self.state, self.started_at = "active", now
                out.append(dict(kind="mission_started", mission=self.id))
            elif self.state == "active":
                if t == "shock":
                    self.shocks += 1
                elif t == "harsh":
                    self.harsh += 1
                elif t == "stop" and e["zone"] == self.dropoff.id and now - self.started_at >= self.min_s():
                    self.state = "done"
                    out.append(dict(kind="mission_done", mission=self.id, amount=self.payout()))
        return out

    def cancel(self) -> list[dict]:
        if self.state in ("offered", "accepted", "active"):
            self.state = "cancelled"
            return [dict(kind="mission_cancelled", mission=self.id)]
        return []

    def accept(self) -> bool:
        """le joueur choisit cette offre : elle n'expire plus et le GPS y guide ; elle démarre toujours à l'arrêt au départ."""
        if self.state != "offered":
            return False
        self.state = "accepted"
        return True

    def refuse(self) -> bool:
        """le joueur écarte une offre (pas une mission en cours)."""
        if self.state not in ("offered", "accepted"):
            return False
        self.state = "refused"
        return True
