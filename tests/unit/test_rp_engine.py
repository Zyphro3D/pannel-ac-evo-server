"""Moteur, règles et métiers RP sur des trajets de synthèse (aucune donnée du jeu)."""

import random

from app.rp import missions, rules
from app.rp.engine import PlayerTrack, Zone

STATION = Zone(1, "station", "Station test", 0, 0, 30, {"price": 3})
RADAR = Zone(2, "radar", "Village", 1000, 0, 50, {"limit": 50, "tolerance": 5})
GARAGE = Zone(3, "garage", "Garage", 2000, 0, 30)
PICK = Zone(4, "pickup", "Café", 3000, 0, 25)
DROP = Zone(5, "dropoff", "Hôtel", 5000, 0, 25)
ZONES = [STATION, RADAR, GARAGE, PICK, DROP]


def drive(track, path, t0=0.0, dt=0.25, **extra):
    """fait rouler le joueur sur une suite de (x, vitesse) ; renvoie tous les événements."""
    out, t = [], t0
    for x, v in path:
        s = dict(t=t, x=x, y=0, z=0, speed=v, car="car_a", fuel=extra.get("fuel", 20), dmg=extra.get("dmg", [0] * 5))
        s.update({k: v2 for k, v2 in extra.items() if k not in ("fuel", "dmg")})
        out += track.feed(s)
        t += dt
    return out


def straight(x0, x1, kmh, dt=0.25):
    step = kmh / 3.6 * dt
    n = max(1, int(abs(x1 - x0) / step))
    return [(x0 + (x1 - x0) * i / n, kmh) for i in range(n + 1)]


def types(evs):
    return [e["type"] for e in evs]


def test_radar_flashe_une_fois_par_passage_et_bareme():
    tr = PlayerTrack(ZONES)
    evs = drive(tr, straight(800, 1200, 80))
    sp = [e for e in evs if e["type"] == "speeding"]
    assert len(sp) == 1 and sp[0]["limit"] == 50
    eff = rules.PlayerRules().on_events(sp, {2: RADAR}, "car_a", {"car_a"}, True, 0)
    assert eff[0]["kind"] == "fine" and (eff[0]["amount"], eff[0]["points"]) == (300 + 250, 3)  # 80 pour 50 + 5 : 25 de trop, à 10 par km/h
    assert rules.speeding_fine(15, rules.config()) == (90 + 150, 1)
    assert rules.speeding_fine(80, rules.config()) == (900 + 800, 6)
    # le prix suit le dépassement dans une même tranche (essai du 06/12 : 5 ou 100 km/h de trop coûtaient pareil)
    assert rules.speeding_fine(55, rules.config())[0] < rules.speeding_fine(150, rules.config())[0]
    assert rules.speeding_fine(15, rules.config({"speeding_per_kmh": 0})) == (90, 1)  # 0 = tranches seules, comme avant


def test_radar_respecte_la_limite():
    tr = PlayerTrack(ZONES)
    assert "speeding" not in types(drive(tr, straight(800, 1200, 54)))


def test_plein_facture_a_la_sortie_de_station():
    tr = PlayerTrack(ZONES)
    path = [(-50 + i, 40) for i in range(0, 50, 10)] + [(0, 0)] * 20
    evs = drive(tr, path)
    t = tr.last["t"]
    for i in range(10):  # le jeu remplit : +2 l par échantillon, voiture arrêtée
        t += 0.25
        evs += tr.feed(dict(t=t, x=0, y=0, z=0, speed=0, car="car_a", fuel=20 + 2 * (i + 1), dmg=[0] * 5))
    for x in range(10, 120, 10):
        t += 0.25
        evs += tr.feed(dict(t=t, x=x, y=0, z=0, speed=40, car="car_a", fuel=40, dmg=[0] * 5))
    ref = [e for e in evs if e["type"] == "refuel"]
    assert len(ref) == 1 and ref[0]["litres"] == 20.0
    eff = rules.PlayerRules().on_events(ref, {1: STATION}, "car_a", {"car_a"}, True, t)
    assert eff == [dict(kind="debit", amount=60, reason="fuel", params=dict(litres=20.0, place="Station test"))]


def test_saut_de_position_detecte_mais_pas_le_bruit():
    tr = PlayerTrack(ZONES)
    drive(tr, straight(0, 100, 50))
    t = tr.last["t"] + 0.25
    assert "jump" not in types(tr.feed(dict(t=t, x=130, y=0, z=0, speed=50, car="car_a")))  # 30 m d'écart : du bruit
    evs = tr.feed(dict(t=t + 0.25, x=4000, y=0, z=0, speed=50, car="car_a"))
    assert "jump" in types(evs)


def test_trou_dans_les_echantillons_saut_seulement_si_impossible():
    tr = PlayerTrack(ZONES)
    drive(tr, straight(0, 100, 50))
    evs = tr.feed(dict(t=tr.last["t"] + 30, x=1100, y=0, z=0, speed=120, car="car_a"))
    assert "jump" not in types(evs)  # 1 km en 30 s sans nouvelles (perte réseau) : 120 km/h, possible
    evs = tr.feed(dict(t=tr.last["t"] + 30, x=5000, y=0, z=0, speed=50, car="car_a"))
    assert "jump" in types(evs)      # 3,9 km en 30 s : téléportation pendant un silence


def test_vitesse_sous_declaree_recalculee_par_les_positions():
    tr = PlayerTrack(ZONES)
    evs = []
    for i in range(80):  # roule à 80 km/h (22 m/s) mais déclare 30
        evs += tr.feed(dict(t=i * 0.25, x=800 + i * 5.55, y=0, z=0, speed=30, car="car_a"))
    assert [e["type"] for e in evs].count("speeding") == 1


def test_remise_a_neuf_au_garage_ou_ailleurs():
    tr = PlayerTrack(ZONES)
    drive(tr, [(2000, 0)] * 4, dmg=[0.2, 0.1, 0, 0, 0])
    evs = tr.feed(dict(t=tr.last["t"] + 0.25, x=2000, y=0, z=0, speed=0, car="car_a", dmg=[0] * 5))
    rep = [e for e in evs if e["type"] == "repair"]
    assert rep and rep[0]["zone"] == 3
    eff = rules.PlayerRules().on_events(rep, {3: GARAGE}, "car_a", set(), False, 0)
    assert eff[0]["reason"] == "repair" and eff[0]["amount"] == 100 + round(0.3 * 1000)
    tr2 = PlayerTrack(ZONES)
    drive(tr2, [(9000, 0)] * 4, dmg=[0.5] * 5)
    rep2 = [e for e in tr2.feed(dict(t=tr2.last["t"] + 0.25, x=9000, y=0, z=0, speed=0, car="car_a", dmg=[0] * 5))
            if e["type"] in ("repair", "tow")]
    eff2 = rules.PlayerRules().on_events(rep2, {}, "car_a", set(), False, 0)
    assert [e["kind"] for e in eff2] == ["debit", "cancel_missions"] and eff2[0]["reason"] == "tow"
    assert eff2[0]["amount"] == 200 + 100 + round(2.5 * 1000)  # dépannage = forfait + prix du garage


def test_voiture_non_possedee_avertissement_puis_amende():
    pr = rules.PlayerRules()
    assert pr.on_events([], {}, "car_b", {"car_a"}, True, 0) == []
    assert [e["kind"] for e in pr.on_events([], {}, "car_b", {"car_a"}, True, 130)] == ["message"]
    assert [e["kind"] for e in pr.on_events([], {}, "car_b", {"car_a"}, True, 610)] == ["fine"]
    assert pr.on_events([], {}, "car_b", {"car_a"}, True, 1000) == []
    assert [e["kind"] for e in pr.on_events([], {}, "car_b", {"car_a"}, True, 610 + 3600)] == ["fine"]
    assert pr.on_events([], {}, "car_a", {"car_a"}, True, 5000) == []  # revenu dans sa voiture : tout repart de zéro
    assert pr.on_events([], {}, "car_b", {"car_a"}, False, 9000) == []  # contrôle désactivé


def test_plafond_de_gains():
    pr = rules.PlayerRules(rules.config({"earn_cap_hour": 1000}))
    assert pr.may_earn(800, 0) == 800
    assert pr.may_earn(800, 10) == 200
    assert pr.may_earn(800, 20) == 0
    assert pr.may_earn(800, 3700) == 800


def test_livraison_complete_avec_choc():
    a, b, reward, deadline = missions.plan("delivery", ZONES, random.Random(1))
    assert (a.id, b.id) == (4, 5) and reward == 600 + round(300 * 2.0)
    m = missions.Mission(1, "delivery", a, b, reward, deadline, offered_at=0)
    tr = PlayerTrack(ZONES)
    evs = drive(tr, straight(2900, 3000, 30) + [(3000, 0)] * 16)
    assert [e["kind"] for e in m.on_events(evs, tr.last["t"])] == ["mission_started"]
    t0 = tr.last["t"]
    evs = drive(tr, straight(3000, 5000, 90), t0=t0 + 0.25)
    evs += tr.feed(dict(t=tr.last["t"] + 0.25, x=5000, y=0, z=0, speed=20, car="car_a", g_lon=3.0))
    evs += drive(tr, [(5000, 0)] * 16, t0=tr.last["t"] + 0.25)
    eff = m.on_events(evs, tr.last["t"])
    assert eff == [dict(kind="mission_done", mission=1, amount=round(reward * 0.85))]


def test_livraison_en_retard_et_offre_expiree():
    m = missions.Mission(2, "delivery", PICK, DROP, 300, 100, offered_at=0)
    assert m.on_events([], 700) == [dict(kind="mission_expired", mission=2)]
    m = missions.Mission(3, "taxi", PICK, DROP, 300, 100, offered_at=0)
    m.on_events([dict(type="stop", zone=4, t=1)], 1)
    assert m.on_events([], 200) == [dict(kind="mission_failed", mission=3, reason="late")]


def test_taxi_paye_au_minimum_meme_secoue():
    m = missions.Mission(4, "taxi", PICK, DROP, 1000, 1000, offered_at=0)
    m.on_events([dict(type="stop", zone=4, t=1)], 1)
    m.on_events([dict(type="shock", t=2)] * 5 + [dict(type="harsh", t=3)] * 10, 3)
    assert m.on_events([dict(type="stop", zone=5, t=9)], 9) == []  # 2 km en 8 s : impossible, pas payé
    assert m.on_events([dict(type="stop", zone=5, t=60)], 60) == [dict(kind="mission_done", mission=4, amount=300)]


def test_pas_de_trajet_possible():
    assert missions.plan("taxi", [STATION, RADAR], random.Random(1)) is None


# --- dépannage (décisions du 05/12/2026) : jamais moins cher que le garage, saut sans dégâts facturé au forfait

def _feed(tr, t, x, dmg=(0,) * 5, susp=(0,) * 4, car="car_a"):
    return tr.feed(dict(t=t, x=x, y=0, z=0, speed=0, car=car, dmg=list(dmg), susp=list(susp)))


def _tows(evs):
    return [e for e in evs if e["type"] == "tow"]


def test_saut_sans_degats_facture_au_forfait_apres_la_fenetre():
    tr = PlayerTrack(ZONES)
    evs = drive(tr, [(9000, 0)] * 4)
    evs += _feed(tr, 1.25, 2000)                      # retour au stand par le menu : 7 km en 0,25 s
    assert not _tows(evs)                              # on attend une éventuelle remise à zéro
    evs += sum((_feed(tr, 1.25 + i * 0.25, 2000) for i in range(1, 16)), [])
    tows = _tows(evs)
    assert len(tows) == 1 and tows[0]["before"] == 0


def test_saut_et_remise_a_zero_un_seul_depannage_meme_atterri_au_garage():
    tr = PlayerTrack(ZONES)
    drive(tr, [(9000, 0)] * 4, dmg=[0.3, 0, 0, 0, 0.2])
    evs = _feed(tr, 1.25, 2000)                        # saut ET dégâts effacés, atterrissage dans la zone garage
    evs += sum((_feed(tr, 1.25 + i * 0.25, 2000) for i in range(1, 16)), [])
    assert not [e for e in evs if e["type"] == "repair"]
    tows = _tows(evs)
    assert len(tows) == 1 and tows[0]["before"] == 0.5


def test_remise_a_zero_puis_saut_un_seul_depannage():
    tr = PlayerTrack(ZONES)
    drive(tr, [(9000, 0)] * 4, dmg=[0.5, 0, 0, 0, 0])
    evs = _feed(tr, 1.0, 9000)                         # dégâts effacés sur place…
    evs += _feed(tr, 1.25, 2000)                       # … puis la voiture apparaît au stand
    evs += sum((_feed(tr, 1.25 + i * 0.25, 2000) for i in range(1, 16)), [])
    assert [e["before"] for e in _tows(evs)] == [0.5]


def test_changement_de_voiture_ni_depannage_ni_reparation():
    tr = PlayerTrack(ZONES)
    drive(tr, [(9000, 0)] * 4, dmg=[0.5, 0, 0, 0, 0])
    evs = _feed(tr, 1.25, 2000, car="car_b")           # nouvelle voiture, neuve, au stand
    evs += sum((_feed(tr, 1.25 + i * 0.25, 2000, car="car_b") for i in range(1, 16)), [])
    assert not _tows(evs) and not [e for e in evs if e["type"] == "repair"]


def test_saut_apres_un_silence_non_facture():
    tr = PlayerTrack(ZONES)
    drive(tr, [(9000, 0)] * 4)
    evs = sum((_feed(tr, 60 + i * 0.25, 2000) for i in range(16)), [])  # reconnexion une minute plus tard
    assert any(e["type"] == "jump" for e in evs) and not _tows(evs)


def test_suspension_comptee_dans_la_reparation():
    tr = PlayerTrack(ZONES)
    drive(tr, [(2000, 0)] * 4, susp=[0, 0.5, 0, 0])   # cas du 05/12 : avant droite à 0,5, carrosserie intacte
    evs = _feed(tr, 1.25, 2000)
    rep = [e for e in evs if e["type"] == "repair"]
    assert rep and rep[0]["before"] == 0.5
    eff = rules.PlayerRules().on_events(rep, {3: GARAGE}, "car_a", set(), False, 0)
    assert eff[0]["amount"] == 100 + 500


def test_prix_du_depannage_et_interrupteur_du_saut():
    r = rules.PlayerRules()
    eff = r.on_events([dict(type="tow", before=0.5, t=1)], {}, "car_a", set(), False, 0)
    assert eff[0]["amount"] == 200 + 100 + 500 and eff[1]["kind"] == "cancel_missions"
    assert r.on_events([dict(type="tow", before=0.0, t=1)], {}, "car_a", set(), False, 0)[0]["amount"] == 200
    r.cfg = rules.config({"tow_jump": 0})
    eff = r.on_events([dict(type="tow", before=0.0, t=1)], {}, "car_a", set(), False, 0)
    assert [e["kind"] for e in eff] == ["cancel_missions"]           # saut seul : missions perdues, rien facturé


def test_messages_peage_et_plein_lisibles():
    """« Péage Péage Touristenfahrten » et « 5.02 litres » vus en jeu le 10/12."""
    assert rules._sans_mot("Péage Touristenfahrten", "péage", "toll") == "Touristenfahrten"
    assert rules._sans_mot("Péage", "péage") == "Péage" and rules._sans_mot("Barrière Nord", "péage") == "Barrière Nord"
    eff = rules.PlayerRules().on_events([dict(type="refuel", zone=None, litres=5.02, t=1)], {}, "car_a", set(), False, 0)
    assert eff[0]["params"]["litres"] == 5


def test_missions_a_accepter_ne_demarrent_pas_seules():
    m = missions.Mission(5, "taxi", PICK, DROP, 300, 100, offered_at=0)
    assert m.on_events([dict(type="stop", zone=4, t=1)], 1, auto=False) == []
    assert m.state == "offered"
    m.state = "accepted"
    assert [e["kind"] for e in m.on_events([dict(type="stop", zone=4, t=2)], 2, auto=False)] == ["mission_started"]
