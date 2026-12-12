"""Voiture du bot (0.10.1) : une voiture autorisée et l'empreinte de son preset, lues dans le paquet du jeu."""
import hashlib
import struct

import pytest

from app.services import ace_tcp_client as t
from app.services import kspkg_reader as k


def _pkg(path, files):
    """Petit paquet au format du jeu : données puis entrées de table de 0x100 octets, le tout masqué."""
    data, table = b"", b""
    for name, content in files.items():
        raw = name.encode()
        head = raw.ljust(0xE0, b"\0") + struct.pack("<IHHQQQ", 0, 0x100, len(raw), 0, len(content), len(data))
        table += k._xor(head)
        data += k._xor(content) + b"\0" * (-len(content) % 0x100)
    # les données d'abord : leurs positions ne dépendent pas de la table
    path.write_bytes(data + table)


def _state(n):
    livery = t._field_str(1, "skin") + t._field_str(100, "0" * 36) + t._field_bytes(101, t._field_varint(2, 306))
    return t._field_str(1, f"content\\cars\\{n}\\data\\{n}.car") + t._field_bytes(10, livery)


def _car(n):
    d = f"content\\cars\\{n}\\presets\\"
    return {d + f"preset_{n}_mech_1.mechanicalcarpreset": f"mech {n}".encode(),
            d + f"{n}_preset_{n}_mech_1_preset_{n}_visual_1.carfinalstate": _state(n)}


def _cfg(*cars):
    return {"Event": {"Cars": [{"name": f"preset_{n}_mech_1", "is_selected": sel} for n, sel in cars]}}


def _sha(n):
    return t._field_bytes(1, t._field_bytes(1, hashlib.sha256(f"mech {n}".encode()).digest()))


@pytest.fixture
def pkg(tmp_path, monkeypatch):
    _pkg(tmp_path / "content.kspkg", _car("x") | _car("y"))
    monkeypatch.setenv("KSPKG_PATH", str(tmp_path / "content.kspkg"))
    return tmp_path


def test_allowed_car_and_its_digest(pkg):
    cfg = _cfg(("x", False), ("y", True))
    c = t._build_connection_request({"steam_id": "1", "car_model": "z"}, cfg)
    assert c.endswith(t._field_str(9, "preset_y_mech_1") + t._field_bytes(12, _sha("y")))
    m = t._build_request_car("Bot", cfg, "1")
    assert m.endswith(t._field_bytes(2, t._field_str(1, "Bot")) + t._field_bytes(4, _sha("y")))
    assert b"content\\cars\\y\\data\\y.car" in m and b"cars\\x" not in m


def test_car_missing_from_package_is_skipped(pkg):
    assert t._bot_car(_cfg(("mod", True), ("x", True)))["mech"] == "preset_x_mech_1"


def test_car_from_an_installed_mod(pkg):
    (pkg / "mods").mkdir()
    _pkg(pkg / "mods" / "drift.kspkg", _car("mod"))
    assert t._bot_car(_cfg(("mod", True)))["sha"] == _sha("mod")


def test_package_updated_is_read_again(pkg):
    assert t._bot_car(_cfg(("w", True))) is None
    _pkg(pkg / "content.kspkg", _car("x") | _car("y") | _car("w"))
    assert t._bot_car(_cfg(("w", True)))["sha"] == _sha("w")


def test_no_package_keeps_the_configured_car(tmp_path, monkeypatch):
    monkeypatch.setenv("KSPKG_PATH", str(tmp_path / "absent.kspkg"))
    cfg = _cfg(("y", True))
    assert t._build_request_car("Bot", cfg) == t._wrap("RequestPlayerCar", t._field_bytes(2, t._field_str(1, "Bot")))
    assert t._build_connection_request({"steam_id": "1", "car_model": "z"}, cfg).endswith(t._field_str(9, "preset_y_mech_1"))


def test_each_server_uses_its_own_config(pkg, monkeypatch):
    """le nom partait avec la voiture du serveur 1, quel que soit le serveur."""
    sent = []
    c = t._get_client(7)
    c.update(sock=type("S", (), {"sendall": lambda self, b: sent.append(b)})(), bot_name="Bot", steam_id="1")
    c["assoc_gen"] = None
    monkeypatch.setattr(t, "_read_active_config", lambda server_id=1: _cfg(("y" if server_id == 7 else "x", True)))
    t._on_udp_associated(7)
    assert len(sent) == 1 and b"cars\\y" in sent[0] and b"cars\\x" not in sent[0]


def test_car_id_is_the_bots_own():
    a, b = t._with_car_id(_state("x"), "765"), t._with_car_id(_state("x"), "766")
    assert a != b and a == t._with_car_id(_state("x"), "765")
    fs = {n: v for n, _, v in t._pb_list(a)}
    lv = {n: v for n, _, v in t._pb_list(fs[10])}
    assert fs[52] == lv[101] and len(lv[100]) == 36 and lv[100] != b"0" * 36


def test_car_created_echoes_server_response():
    resp = t._field_bytes(1, b"\x18\x02") + t._field_bytes(2, t._field_str(1, "Bot")) + t._field_bytes(3, b"\x08\x01") + t._field_varint(4, 1)
    m = t._build_car_created(resp)
    assert m == t._wrap("GameCarCreatedEvent", t._field_bytes(1, t._field_bytes(1, b"\x18\x02") + t._field_bytes(2, t._field_str(1, "Bot")) + t._field_bytes(3, b"\x08\x01") + t._field_bytes(4, b"")))
    assert t._build_car_created(t._field_bytes(2, t._field_str(1, "Bot"))) is None
