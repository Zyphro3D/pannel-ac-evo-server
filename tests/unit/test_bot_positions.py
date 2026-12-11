"""Positions des voitures relayées au bot par UDP (paquets 0x01 réels de la capture du 11/12/2026, serveur 0.10.1)."""
import struct

import pytest

from app.services import ace_tcp_client as t

# 22:42:36 UTC : ligne droite à 129 km/h, 4e rapport (voiture #1 = Florian dans le journal du serveur)
FAST = bytes.fromhex("0100f405e10c0007007175564526871744779e98459a8e893f81b7523df85cb9bb7fc8fbc1740ed03f0c3088418d8d8d8dff7ff21c04ff000100000000006a")
# 22:42:01 UTC, un peu plus tôt sur le trajet
EARLY = bytes.fromhex("01008e4f580c000700bad26c45781f1244961c9845f299c53fcfb4463da575843cf27220c125ba243f16169c3e81838282c27c39110200ff01000000010149")
# trafic IA (type 0x0d) : à ignorer
AI = bytes.fromhex("0d00427203003f69514506db1844f1fc9945404cf6bcd86702bf7911d2bc4f105c3f7b8e2dc1aa2b773ff345be40500090003348")


def test_paquet_reel_decode():
    p = t.parse_car_update(FAST)
    assert p["num"] == 1
    assert p["x"] == pytest.approx(3431.3, abs=0.1) and p["z"] == pytest.approx(4883.8, abs=0.1)
    assert p["y"] == pytest.approx(606.1, abs=0.1)
    assert p["speed"] == pytest.approx(129, abs=1)
    assert p["gear"] == 4 and p["rpm"] == 7410


def test_trafic_ia_et_paquets_abimes_ignores():
    assert t.parse_car_update(AI) is None
    assert t.parse_car_update(FAST[:40]) is None
    nan = bytearray(FAST)
    nan[9:13] = struct.pack("<f", float("nan"))
    assert t.parse_car_update(bytes(nan)) is None
    fou = bytearray(FAST)
    fou[33:37] = struct.pack("<f", 5000.0)   # 5 km/s : saut aberrant
    assert t.parse_car_update(bytes(fou)) is None


def test_position_reliee_au_pilote_du_journal(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(t.time, "monotonic", lambda: clock[0])
    sid = 990001
    c = t._get_client(sid)
    try:
        c["num_to_sid"]["1"] = "76561190000000001"
        c["leaderboard"]["76561190000000001"] = {"name": "Pilote Test"}
        t._on_car_update(c, EARLY)
        clock[0] += 35.0
        t._on_car_update(c, FAST)
        cars = t.car_positions(sid)
        assert len(cars) == 1
        car = cars[0]
        assert car["steam_id"] == "76561190000000001" and car["name"] == "Pilote Test"
        assert car["x"] == pytest.approx(3431.3, abs=0.1)
        assert len(car["trail"]) == 2
        clock[0] += t.CAR_POS_FRESH_S + 1    # plus rien reçu : la voiture disparaît de la carte
        assert t.car_positions(sid) == []
        clock[0] += t.CAR_POS_FORGET_S       # puis elle est oubliée
        t.car_positions(sid)
        assert c["udp_cars"] == {}
    finally:
        with t._clients_lock:
            t._clients.pop(sid, None)


def test_pilote_inconnu_garde_son_numero(monkeypatch):
    sid = 990002
    c = t._get_client(sid)
    try:
        t._on_car_update(c, FAST)
        car = t.car_positions(sid)[0]
        assert car["steam_id"] == "" and car["name"] == "#1"
    finally:
        with t._clients_lock:
            t._clients.pop(sid, None)
