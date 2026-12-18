"""Carte du monde du freeroam (FreeRoamWorldMapCars, serveur dédié 0.10.2).

Unités vérifiées sur le décodeur du jeu (fonction 1414b1510 de l'exe 27449094, relevé du 18/12/2026) :
x et z en mètres entiers, cap sur un octet valant `octet * (2*pi/256) - pi` radians.
"""
import math

import pytest

from app.services import ace_tcp_client as t


def _packed(nums):
    return b"".join(t._varint(n) for n in nums)


def _zig(vals):
    return _packed([(v << 1) ^ (v >> 63) if v < 0 else v << 1 for v in vals])


def _payload(nums, xs, zs, heads, removed=()):
    buf = (t._field_bytes(1, _packed(nums)) + t._field_bytes(2, _zig(xs)) + t._field_bytes(3, _zig(zs))
           + t._field_bytes(4, bytes(heads)))
    if removed:
        buf += t._field_bytes(5, _packed(list(removed)))
    return buf


@pytest.fixture
def client():
    sid = 990101
    c = t._get_client(sid)
    yield sid, c
    with t._clients_lock:
        t._clients.pop(sid, None)


def test_abonnement_encode():
    """L'enveloppe porte le nom du message ; le serveur n'attend aucun numéro."""
    msg = t._build_world_map_subscription(True)
    assert msg[2:4] == b"\x02\x00"
    name_len = msg[4]
    assert msg[5:5 + name_len] == b"FreeRoamWorldMapSubscription"
    assert t._parse_proto(msg[5 + name_len:]) == {1: [1]}
    assert t._parse_proto(t._build_world_map_subscription(False)[5 + name_len:]) == {1: [0]}


def test_positions_et_cap_decodes(client):
    sid, c = client
    # 0 -> -pi, 64 -> -pi/2, 128 -> 0
    t._on_world_map_cars(_payload([3, 7], [1500, -2400], [-800, 4900], [128, 64]), sid)
    cars = {e["num"]: e for e in t.world_map_cars(sid)}
    assert set(cars) == {3, 7}
    assert cars[3]["x"] == pytest.approx(1500.0) and cars[3]["z"] == pytest.approx(-800.0)
    assert cars[7]["x"] == pytest.approx(-2400.0) and cars[7]["z"] == pytest.approx(4900.0)
    assert cars[3]["heading"] == pytest.approx(0.0, abs=1e-6)
    assert cars[7]["heading"] == pytest.approx(-math.pi / 2, abs=1e-6)


def test_voitures_retirees(client):
    sid, _c = client
    t._on_world_map_cars(_payload([1, 2], [0, 10], [0, 10], [0, 0]), sid)
    t._on_world_map_cars(_payload([2], [20], [20], [0], removed=[1]), sid)
    assert [e["num"] for e in t.world_map_cars(sid)] == [2]


def test_message_incoherent_ignore(client, caplog):
    """Le jeu rejette un message dont les tableaux n'ont pas la même longueur : on fait pareil."""
    sid, c = client
    t._on_world_map_cars(_payload([1, 2, 3], [0, 10], [0, 10], [0, 0]), sid)
    assert t.world_map_cars(sid) == []
    assert c["map_cars"] == {}


def test_oubli_par_age(client, monkeypatch):
    sid, c = client
    clock = [500.0]
    monkeypatch.setattr(t.time, "monotonic", lambda: clock[0])
    t._on_world_map_cars(_payload([4], [100], [200], [0]), sid)
    clock[0] += t.MAP_CARS_FRESH_S + 1
    assert t.world_map_cars(sid) == []
    clock[0] += t.CAR_POS_FORGET_S
    t._on_world_map_cars(_payload([5], [0], [0], [0]), sid)   # la purge se fait à la réception
    assert list(c["map_cars"]) == [5]


def test_fusion_avec_le_direct_udp(client, monkeypatch):
    """L'UDP est plus complet : une voiture vue des deux sources n'apparaît qu'une fois, en 'udp'."""
    from tests.unit.test_bot_positions import FAST          # voiture #1
    sid, c = client
    clock = [1000.0]
    monkeypatch.setattr(t.time, "monotonic", lambda: clock[0])
    t._on_car_update(c, FAST)
    t._on_world_map_cars(_payload([1, 9], [0, 1234], [0, 5678], [0, 128]), sid)
    cars = {e["num"]: e for e in t.car_positions(sid)}
    assert set(cars) == {1, 9}
    assert cars[1]["source"] == "udp" and cars[1]["speed"] is not None
    assert cars[9]["source"] == "map"
    assert cars[9]["x"] == pytest.approx(1234.0) and cars[9]["z"] == pytest.approx(5678.0)
    assert cars[9]["speed"] is None and cars[9]["rpm"] is None and cars[9]["gear"] is None
    assert cars[9]["trail"] == []


def test_bornes_a_la_frontiere_de_confiance(client):
    """Le message vient du serveur de jeu : nombre de voitures et coordonnées sont bornés avant d'être rangés."""
    sid, c = client
    trop = list(range(t.MAP_CARS_MAX + 1))
    t._on_world_map_cars(_payload(trop, [0] * len(trop), [0] * len(trop), [0] * len(trop)), sid)
    assert c["map_cars"] == {}
    t._on_world_map_cars(_payload([1, 2], [10, 9_000_000], [20, 0], [0, 0]), sid)
    assert list(c["map_cars"]) == [1]
