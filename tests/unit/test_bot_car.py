"""Voiture du bot (0.10.1) : empreintes rejouées depuis data/bot_car.json, sinon ancien message."""
import json

from app.services import ace_tcp_client as t


def _tpl(tmp_path, monkeypatch):
    p = tmp_path / "bot_car.json"
    p.write_text(json.dumps({"mech": "preset_x_mech_1", "car_spawn_data": "1801", "car_sha_list": "0a020a00"}))
    monkeypatch.setattr(t, "BOT_CAR_PATH", str(p))


def test_without_template_old_message(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "BOT_CAR_PATH", str(tmp_path / "absent.json"))
    assert t._build_request_car("Bot", {}) == t._wrap("RequestPlayerCar", t._field_bytes(2, t._field_str(1, "Bot")))


def test_template_sends_car_and_digests(tmp_path, monkeypatch):
    _tpl(tmp_path, monkeypatch)
    cfg = {"Event": {"Cars": [{"name": "preset_y_mech_1"}, {"name": "preset_x_mech_1", "is_selected": True}]}}
    m = t._build_request_car("Bot", cfg)
    assert m.endswith(t._field_bytes(1, bytes.fromhex("1801")) + t._field_bytes(2, t._field_str(1, "Bot")) + t._field_bytes(4, bytes.fromhex("0a020a00")))
    c = t._build_connection_request({"steam_id": "1", "car_model": "z"}, cfg)
    assert c.endswith(t._field_str(9, "preset_x_mech_1") + t._field_bytes(12, bytes.fromhex("0a020a00")))


def test_template_car_not_allowed_falls_back(tmp_path, monkeypatch):
    _tpl(tmp_path, monkeypatch)
    cfg = {"Event": {"Cars": [{"name": "preset_y_mech_1", "is_selected": True}, {"name": "preset_x_mech_1"}]}}
    assert t._bot_car(cfg) is None
    assert t._build_connection_request({"steam_id": "1", "car_model": "z"}, cfg).endswith(t._field_str(9, "preset_y_mech_1"))


def test_car_id_is_the_bots_own():
    """identifiant du joueur capturé remplacé (sinon deux voitures identiques : le joueur ne peut plus se connecter)."""
    pair = t._field_varint(1, 111) + t._field_varint(2, 222)
    livery = t._field_str(1, "skin") + t._field_str(100, "0000006f-0000-0000-0000-0000000000de") + t._field_bytes(101, pair)
    final = t._field_str(1, "content\\cars\\x") + t._field_bytes(10, livery) + t._field_bytes(52, pair)
    spawn = t._field_varint(3, 2) + t._field_bytes(5, t._field_str(1, "type.googleapis.com/CarFinalStateData") + t._field_bytes(2, final))
    a, b = t._with_car_id(spawn, "765"), t._with_car_id(spawn, "766")
    assert a != spawn and a != b and a == t._with_car_id(spawn, "765")
    assert b"content\\cars\\x" in a and pair not in a and b"0000006f" not in a
    fs = dict((n, v) for n, _, v in t._pb_list(dict((n, v) for n, _, v in t._pb_list(dict((n, v) for n, _, v in t._pb_list(a))[5]))[2]))
    lv = dict((n, v) for n, _, v in t._pb_list(fs[10]))
    assert fs[52] == lv[101] and len(lv[100]) == 36


def test_car_created_echoes_server_response():
    resp = t._field_bytes(1, b"\x18\x02") + t._field_bytes(2, t._field_str(1, "Bot")) + t._field_bytes(3, b"\x08\x01") + t._field_varint(4, 1)
    m = t._build_car_created(resp)
    assert m == t._wrap("GameCarCreatedEvent", t._field_bytes(1, t._field_bytes(1, b"\x18\x02") + t._field_bytes(2, t._field_str(1, "Bot")) + t._field_bytes(3, b"\x08\x01") + t._field_bytes(4, b"")))
    assert t._build_car_created(t._field_bytes(2, t._field_str(1, "Bot"))) is None
