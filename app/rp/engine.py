"""Moteur RP : transforme les échantillons de télémétrie d'un joueur en événements.

Pur (ni Flask ni base) : testé par le simulateur. Un échantillon vient de l'agent du joueur (ZCoach) :
    {t: s (horloge de l'agent), x, y, z: m (plan horizontal = x, z), speed: km/h, car: str, fuel: l,
     dmg: [5 valeurs], susp: [4 valeurs, facultatif], g_lat, g_lon: g, pit: bool, status: int}
Rien n'est stocké ici au-delà de l'état courant du joueur (les positions ne sont jamais gardées : RGPD).

Événements produits (dict avec « type ») :
- zone_enter / zone_exit       : entrée et sortie d'une zone (cercle x, z, rayon)
- stop                         : arrêt (< STOP_KMH pendant STOP_S) dans une zone, une fois par passage
- speeding                     : vitesse au-dessus de la limite d'un radar (tolérance comprise), une fois par passage
- refuel                       : litres ajoutés pendant un passage en station (émis à la sortie de la zone)
- repair                       : dégâts remis à zéro d'un coup dans un garage, sans saut
- tow                          : dépannage : remise à zéro hors garage, ou saut voulu (menu, retour au stand), avec ou
                                 sans dégâts ; « before » = dégâts effacés (0 si aucun). Un saut et sa remise à zéro
                                 font un seul dépannage, même si la voiture atterrit dans un garage.
- jump                         : saut de position impossible en roulant (téléportation, réapparition)
- car_change                   : nouvelle voiture conduite
- shock / harsh                : choc (accélération totale forte) ou freinage/virage brutal
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

STOP_KMH = 3.0           # en dessous : la voiture est arrêtée
STOP_S = 3.0             # durée d'arrêt pour compter « arrêté dans la zone »
GAP_S = 5.0              # trou dans les échantillons au-delà duquel on repart de zéro (perte réseau, pause)
JUMP_MIN_M = 60.0        # un saut de moins de 60 m n'est jamais une téléportation (bruit, extrapolation réseau)
JUMP_FACTOR = 2.5        # marge sur la distance permise par la vitesse mesurée
VMAX_KMH = 350.0         # vitesse maximale plausible : au-delà, entre deux points, c'est un saut (même après un trou)
REFUEL_MIN_L = 0.3       # en dessous : bruit de mesure, pas un plein
REPAIR_MIN = 0.15        # baisse minimale de la somme des dégâts pour parler de remise à neuf
SHOCK_G = 2.5            # choc (accident) : accélération horizontale totale
TOW_WINDOW_S = 3.0       # un saut et une remise à zéro à moins de 3 s font un seul dépannage
HARSH_G = 0.9            # freinage ou virage brutal (colis fragile, confort du client)


@dataclass
class Zone:
    id: int
    kind: str            # station, radar, garage, dealer, pickup, dropoff, landmark
    name: str
    x: float
    z: float
    r: float
    params: dict = field(default_factory=dict)

    def contains(self, x: float, z: float) -> bool:
        return (x - self.x) ** 2 + (z - self.z) ** 2 <= self.r ** 2


@dataclass
class _Stay:
    """état d'un passage dans une zone."""
    since: float
    stopped_since: float | None = None
    stop_sent: bool = False
    speeding_sent: bool = False
    fuel_added: float = 0.0


def _damage(s: dict) -> float:
    """dégâts totaux en zones : carrosserie (5) + suspension (4 roues).
    shortcut: une roue de suspension vaut une zone de carrosserie ; tarif séparé si l'essai réel le demande."""
    return sum(s.get("dmg") or [0]) + sum(s.get("susp") or [0])


class PlayerTrack:
    """état courant d'un joueur, nourri échantillon par échantillon."""

    def __init__(self, zones: list[Zone] | None = None):
        self.zones = list(zones or [])
        self.last: dict | None = None
        self.inside: dict[int, _Stay] = {}
        self.car: str | None = None
        self.shocked_until = 0.0
        self.jump_at: float | None = None   # saut voulu en attente d'une remise à zéro (TOW_WINDOW_S)
        self.tow_at = -1e9                  # dernier dépannage facturé
        self.car_at = -1e9                  # dernier changement de voiture : la nouvelle arrive au stand, à neuf

    def set_zones(self, zones: list[Zone]) -> None:
        keep = {z.id for z in zones}
        self.zones = list(zones)
        self.inside = {k: v for k, v in self.inside.items() if k in keep}

    def feed(self, s: dict) -> list[dict]:
        """ajoute un échantillon et renvoie les événements qu'il déclenche."""
        out: list[dict] = []
        t = float(s["t"])
        prev = self.last
        if prev is not None and t <= prev["t"]:
            return out  # rejoué ou dans le désordre : ignoré
        x, z = float(s["x"]), float(s["z"])
        speed = float(s.get("speed") or 0.0)

        if self.jump_at is not None and t - self.jump_at > TOW_WINDOW_S:
            out.append(dict(type="tow", before=0.0, t=self.jump_at))  # saut sans remise à zéro : dépannage seul
            self.jump_at, self.tow_at = None, self.jump_at

        car = s.get("car") or None
        if car and car != self.car:
            if self.car is not None:
                out.append(dict(type="car_change", old=self.car, new=car, t=t))
                self.car_at, self.jump_at = t, None
            self.car = car
        fresh_car = t - self.car_at <= TOW_WINDOW_S

        jumped = False
        if prev is not None:
            # trou ou pas, un déplacement plus rapide que VMAX_KMH est un saut : se téléporter pendant un silence ne paie pas
            dt = t - prev["t"]
            dist = math.hypot(x - prev["x"], z - prev["z"])
            limit = max(JUMP_MIN_M, VMAX_KMH / 3.6 * dt) if dt > GAP_S else \
                max(JUMP_MIN_M, min(VMAX_KMH / 3.6 * dt, max(speed, prev.get("speed") or 0.0) / 3.6 * dt * JUMP_FACTOR))
            if dist > limit:
                out.append(dict(type="jump", dist=round(dist, 1), dt=round(dt, 2), t=t, x=x, z=z))
                # facturé seulement sans trou (après un silence : reconnexion, changement de serveur) ni nouvelle voiture
                if dt <= GAP_S and not fresh_car and t - self.tow_at > TOW_WINDOW_S:
                    jumped = True
            elif 0.2 <= dt <= GAP_S:
                speed = max(speed, dist / dt * 3.6)  # vitesse déclarée sous-estimée : on garde celle des positions
        if prev is not None and t - prev["t"] <= GAP_S:
            dmg0, dmg1 = _damage(prev), _damage(s)
            if dmg0 - dmg1 >= REPAIR_MIN and not fresh_car:
                where = next((zn for zn in self.zones if zn.kind == "garage" and zn.contains(x, z)), None)
                if jumped or self.jump_at is not None or where is None:
                    out.append(dict(type="tow", before=round(dmg0, 3), t=t))
                    self.jump_at, self.tow_at, jumped = None, t, False
                else:
                    out.append(dict(type="repair", before=round(dmg0, 3), after=round(dmg1, 3), t=t, zone=where.id))
            df = float(s.get("fuel") or 0.0) - float(prev.get("fuel") or 0.0)
            if df > 0:
                for zid, stay in self.inside.items():
                    zn = self._zone(zid)
                    if zn and zn.kind == "station":
                        stay.fuel_added += df
        elif prev is not None:
            self.inside.clear()  # trop long sans nouvelles : on ne prolonge pas les passages
        if jumped:
            self.jump_at = t

        g = math.hypot(float(s.get("g_lat") or 0.0), float(s.get("g_lon") or 0.0))
        if g >= SHOCK_G and t >= self.shocked_until:
            out.append(dict(type="shock", g=round(g, 2), t=t, x=x, z=z))
            self.shocked_until = t + 2.0  # un accident = un seul choc, pas un par échantillon
        elif HARSH_G <= g < SHOCK_G:
            out.append(dict(type="harsh", g=round(g, 2), t=t))

        now_in = {zn.id for zn in self.zones if zn.contains(x, z)}
        for zid in list(self.inside):
            if zid not in now_in:
                stay = self.inside.pop(zid)
                zn = self._zone(zid)
                if zn and zn.kind == "station" and stay.fuel_added >= REFUEL_MIN_L:
                    out.append(dict(type="refuel", zone=zid, litres=round(stay.fuel_added, 2), t=t))
                out.append(dict(type="zone_exit", zone=zid, t=t))
        for zid in now_in:
            if zid not in self.inside:
                self.inside[zid] = _Stay(since=t)
                out.append(dict(type="zone_enter", zone=zid, t=t))
        for zid in now_in:
            stay, zn = self.inside[zid], self._zone(zid)
            if speed < STOP_KMH:
                if stay.stopped_since is None:
                    stay.stopped_since = t
                elif not stay.stop_sent and t - stay.stopped_since >= STOP_S:
                    stay.stop_sent = True
                    out.append(dict(type="stop", zone=zid, t=t))
            else:
                stay.stopped_since = None
            if zn.kind == "radar" and not stay.speeding_sent:
                limit = float(zn.params.get("limit") or 0)
                tol = float(zn.params.get("tolerance", 5))
                if limit > 0 and speed > limit + tol:
                    stay.speeding_sent = True
                    out.append(dict(type="speeding", zone=zid, speed=round(speed), limit=round(limit), t=t, x=x, z=z))

        self.last = dict(t=t, x=x, z=z, speed=speed, fuel=s.get("fuel"), dmg=list(s.get("dmg") or []),
                         susp=list(s.get("susp") or []))
        return out

    def _zone(self, zid: int) -> Zone | None:
        return next((z for z in self.zones if z.id == zid), None)
