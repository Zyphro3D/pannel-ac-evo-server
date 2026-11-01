#!/usr/bin/env python3
"""Simulateur RP : de faux joueurs roulent sur une carte de synthèse et envoient leur télémétrie comme ZCoach.

Sert à tester et montrer le module RP sans le jeu (avant la 0.10). Aucune donnée du jeu : la carte est un rectangle de routes.

Deux modes :
- en mémoire (par défaut) : panneau complet dans ce processus, base temporaire, temps accéléré ; affiche un bilan.
      python tests/rp_simulator.py --minutes 30
- vers un panneau réel (démo de la carte en direct) : jetons d'appareil déjà liés, un par profil.
      python tests/rp_simulator.py --url https://panel.local --token livreur=XXXX --token chauffard=YYYY --realtime

Profils : livreur (suit les missions de son téléphone), chauffard (radars trop vite), tricheur (se téléporte pendant
ses missions), voleur (conduit une voiture qu'il n'a pas achetée).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

DT = 0.25          # pas des échantillons (s), comme l'agent (4 Hz)
BATCH = 8          # échantillons par envoi (2 s)

# Carte de synthèse : une boucle de 4 km × 2 km, des lieux sur les bords.
LOOP = [(0, 0), (4000, 0), (4000, 2000), (0, 2000)]
ZONES = [
    dict(kind="station", name="Station Nord", x=2000, z=2000, r=30, params={"price": 2}),
    dict(kind="radar", name="Radar du village", x=1000, z=0, r=60, params={"limit": 50}),
    dict(kind="radar", name="Radar de la côte", x=4000, z=1000, r=60, params={"limit": 70}),
    dict(kind="garage", name="Garage Ouest", x=0, z=1000, r=30),
    dict(kind="dealer", name="Concession", x=0, z=1500, r=30),
    dict(kind="pickup", name="Café du Ring", x=2500, z=0, r=30),
    dict(kind="pickup", name="Gare", x=4000, z=400, r=30),
    dict(kind="dropoff", name="Hôtel", x=3000, z=2000, r=30),
    dict(kind="dropoff", name="Château", x=0, z=500, r=30),
]
CARS = [dict(key="sim_berline", label="Berline", price=0), dict(key="sim_sport", label="Sportive", price=5000)]


class Driver:
    """un faux joueur : avance vers une cible, ralentit pour s'arrêter, respecte (ou pas) les radars."""

    def __init__(self, name, profile, car="sim_berline", start=(200, 0)):
        self.name, self.profile, self.car = name, profile, car
        self.x, self.z = start
        self.t = 0.0
        self.speed = 0.0
        self.fuel = 10.0
        self.wp = 1
        self.phone: dict = {}
        self.stop_left = 0.0
        self.msgs: list[str] = []
        self.target_kind = None

    def cruise(self) -> float:
        return {"chauffard": 115.0, "voleur": 80.0}.get(self.profile, 70.0)

    def _limit_here(self) -> float:
        if self.profile == "chauffard":
            return 1e9
        for zn in ZONES:
            if zn["kind"] == "radar" and math.hypot(self.x - zn["x"], self.z - zn["z"]) < zn["r"] + 40:
                return float(zn["params"]["limit"]) - 3
        return 1e9

    def target(self):
        m = self.phone.get("mission")
        if self.profile in ("livreur", "tricheur") and m:
            return tuple(m["pickup_xz"] if m["state"] == "offered" else m["dropoff_xz"]), True
        if self.fuel < 3:
            st = next(z for z in ZONES if z["kind"] == "station")
            return (st["x"], st["z"]), True
        return LOOP[self.wp % len(LOOP)], False

    def step(self) -> dict:
        self.t += DT
        if self.stop_left > 0:
            self.stop_left -= DT
            self.speed = 0.0
            if self.fuel < 3 and self._in("station"):
                self.fuel = min(60.0, self.fuel + 4.0)  # la pompe du jeu remplit pendant l'arrêt
        else:
            (tx, tz), stop_there = self.target()
            dist = math.hypot(tx - self.x, tz - self.z)
            m = self.phone.get("mission")
            if self.profile == "tricheur" and m and m["state"] == "active" and dist > 300:
                self.x, self.z = tx, tz  # téléportation : le moteur doit la voir
                dist = 0.0
            want = min(self.cruise(), self._limit_here())
            if stop_there:
                want = min(want, max(0.0, dist * 1.2))
            self.speed += max(-12.0, min(6.0, want - self.speed))
            step = self.speed / 3.6 * DT
            if dist <= max(step, 3.0):
                self.x, self.z = tx, tz
                if stop_there:
                    self.speed, self.stop_left = 0.0, 6.0
                else:
                    self.wp += 1
            else:
                self.x += (tx - self.x) / dist * step
                self.z += (tz - self.z) / dist * step
            self.fuel = max(0.0, self.fuel - step / 1000 * 0.09)
        return dict(t=round(self.t, 2), x=round(self.x, 2), y=0, z=round(self.z, 2), speed=round(self.speed, 1),
                    car=self.car, fuel=round(self.fuel, 2), dmg=[0] * 5, g_lat=0, g_lon=0, pit=False, status=2)

    def _in(self, kind):
        return any(z["kind"] == kind and math.hypot(self.x - z["x"], self.z - z["z"]) <= z["r"] for z in ZONES)


def profiles():
    return [Driver("Livreur", "livreur", start=(200, 0)), Driver("Chauffard", "chauffard", start=(600, 0)),
            Driver("Tricheur", "tricheur", start=(3500, 2000)), Driver("Voleur", "voleur", car="sim_sport", start=(0, 1800))]


# ── Mode en mémoire ───────────────────────────────────────────────────────────

def run_inprocess(minutes: float) -> dict:
    tmp = tempfile.mkdtemp(prefix="rp-sim-")
    for k, v in (("SECRET_KEY", "sim"), ("ADMIN_PASSWORD", "sim-admin"), ("SUPERADMIN_PASSWORD", "sim-super"),
                 ("SUPERADMIN_USERNAME", "superadmin"), ("DATABASE_URL", f"sqlite:///{tmp}/sim.db"),
                 ("ACESERVER_DIR", tmp), ("CONFIGS_DIR", tmp + "/configs"), ("PANEL_DISABLE_MAINTENANCE", "1"),
                 ("RP_ENABLED", "1"), ("RP_REQUIRE_CONNECTED", "false")):
        os.environ[k] = v
    os.makedirs(tmp + "/configs", exist_ok=True)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import app as app_pkg
    app_pkg._SETTINGS_PATH = Path(tmp) / "settings.json"
    from app import create_app, limiter
    from app.rp.models import CONSENT_VERSION, RpCar, RpDevice, RpOwnership, RpPlayer, token_hash
    from app.services.database import db
    flask_app = create_app()
    flask_app.config["WTF_CSRF_ENABLED"] = False
    limiter.enabled = False
    c = flask_app.test_client()
    c.post("/login", data={"username": "superadmin", "password": "sim-super"})
    assert c.post("/admin/rp/api/zones/import", json={"zones": ZONES}).get_json()["ok"]
    for car in CARS:
        c.post("/admin/rp/api/cars", json=car)

    drivers = profiles()
    tokens = {}
    with flask_app.app_context():
        berline = RpCar.query.filter_by(key="sim_berline").first()
        for i, d in enumerate(drivers):
            sid = f"7656119{9000000000 + i:010d}"
            db.session.add(RpPlayer(steam_id=sid, name=d.name, consent_version=CONSENT_VERSION,
                                    available=d.profile in ("livreur", "tricheur"), balance=500))
            db.session.flush()
            db.session.add(RpOwnership(steam_id=sid, car_id=berline.id))
            tok = f"sim-token-{i}"
            db.session.add(RpDevice(steam_id=sid, token_hash=token_hash(tok)))
            tokens[d.name] = tok
        db.session.commit()

    import types
    from app.rp import live as rp_live
    clock = [1e6]
    rp_live.time = types.SimpleNamespace(monotonic=lambda: clock[0])  # le serveur date à la réception : on fait passer le temps
    steps = int(minutes * 60 / DT)
    for d in drivers:
        clock[0] += 3600  # chaque profil roule dans sa propre heure (le plafond horaire est compté en base)
        batch = []
        h = {"Authorization": "Bearer " + tokens[d.name]}
        for _ in range(steps):
            batch.append(d.step())
            if len(batch) == BATCH:
                clock[0] += BATCH * DT
                r = c.post("/api/rp/v1/telemetry", json={"samples": batch}, headers=h)
                batch = []
                if r.status_code == 200:
                    d.phone = r.get_json()
                    d.msgs += [m["text"] for m in d.phone["messages"]]

    report = {}
    with flask_app.app_context():
        from app.rp.models import RpFine, RpMission
        for i, d in enumerate(drivers):
            sid = f"7656119{9000000000 + i:010d}"
            p = db.session.get(RpPlayer, sid)
            ms = RpMission.query.filter_by(steam_id=sid).all()
            report[d.name] = dict(
                balance=p.balance, points=p.points,
                fines=[(f.reason, f.amount) for f in RpFine.query.filter_by(steam_id=sid)],
                missions={s: sum(1 for m in ms if m.state == s) for s in ("done", "failed", "cancelled", "expired", "offered", "active")},
                messages=d.msgs[:12],
            )
    return report


# ── Mode réseau (panneau réel) ────────────────────────────────────────────────

def run_http(url: str, tokens: dict, minutes: float, realtime: bool) -> None:
    drivers = [d for d in profiles() if d.name.lower() in tokens]
    if not drivers:
        sys.exit("aucun jeton pour les profils livreur, chauffard, tricheur, voleur")
    end = time.monotonic() + minutes * 60
    batches = {d.name: [] for d in drivers}
    while time.monotonic() < end:
        for d in drivers:
            batches[d.name].append(d.step())
            if len(batches[d.name]) == BATCH:
                req = urllib.request.Request(url.rstrip("/") + "/api/rp/v1/telemetry",
                                             data=json.dumps({"samples": batches[d.name]}).encode(), method="POST",
                                             headers={"Content-Type": "application/json",
                                                      "Authorization": "Bearer " + tokens[d.name.lower()]})
                batches[d.name] = []
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        d.phone = json.loads(r.read())
                        for m in d.phone.get("messages", []):
                            print(f"[{d.name}] {m['text']}")
                except Exception as e:  # le simulateur continue : on montre l'erreur et on avance
                    print(f"[{d.name}] erreur : {e}")
        if realtime:
            time.sleep(DT)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--minutes", type=float, default=20)
    ap.add_argument("--url")
    ap.add_argument("--token", action="append", default=[], help="profil=jeton (livreur, chauffard, tricheur, voleur)")
    ap.add_argument("--realtime", action="store_true")
    a = ap.parse_args(argv)
    if a.url:
        run_http(a.url, dict(t.split("=", 1) for t in a.token), a.minutes, a.realtime)
        return
    for name, r in run_inprocess(a.minutes).items():
        print(f"\n== {name} : solde {r['balance']}, points {r['points']}, missions {r['missions']}")
        for f in r["fines"]:
            print(f"   amende {f[0]} : {f[1]}")
        for m in r["messages"]:
            print(f"   « {m} »")


if __name__ == "__main__":
    main()
