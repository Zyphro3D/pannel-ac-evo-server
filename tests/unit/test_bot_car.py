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
