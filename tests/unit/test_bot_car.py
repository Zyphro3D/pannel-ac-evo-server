"""Voiture du bot (0.10.1) : une voiture autorisée et l'empreinte de son preset visuel, lues dans le paquet du jeu."""
import hashlib
import socket
import struct
import threading
import time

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
            d + f"preset_{n}_visual_1.visualcarpreset": f"visuel {n}".encode(),
            d + f"{n}_preset_{n}_mech_1_preset_{n}_visual_1.carfinalstate": _state(n)}


def _cfg(*cars):
    return {"Event": {"Cars": [{"name": f"preset_{n}_mech_1", "is_selected": sel} for n, sel in cars]}}


def _sha(n):
    return t._field_bytes(1, t._field_bytes(1, hashlib.sha256(f"visuel {n}".encode()).digest()))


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


def test_preset_names_without_the_usual_prefix(pkg):
    """les Caterham : preset « ks_caterham_acmd_mech_1 », même début que le nom de la voiture."""
    d = "content\\cars\\ks_cat\\presets\\"
    _pkg(pkg / "content.kspkg", {d + "ks_cat_mech_1.mechanicalcarpreset": b"m", d + "ks_cat_visual_1.visualcarpreset": b"visuel cat",
                                 d + "ks_cat_ks_cat_mech_1_ks_cat_visual_1.carfinalstate": _state("cat")})
    assert t._bot_car({"Event": {"Cars": [{"name": "ks_cat_mech_1", "is_selected": True}]}})["sha"] == _sha("cat")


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
    # l'association envoie aussi l'abonnement à la carte du monde : on ne regarde que la demande de voiture
    demandes = [b for b in sent if b"RequestPlayerCar" in b]
    assert len(demandes) == 1 and b"cars\\y" in demandes[0] and b"cars\\x" not in demandes[0]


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


def test_mod_of_this_server_only(pkg):
    for d in ("mods", "mods-server/1", "mods-server/2"):
        (pkg / d).mkdir(parents=True)
    for d in ("mods", "mods-server/2"):
        _pkg(pkg / d / "drift.kspkg", _car("mod"))
    assert t._bot_car(_cfg(("mod", True)), "1", 2)["sha"] == _sha("mod")
    assert t._bot_car(_cfg(("mod", True)), "1", 1) is None


class _Server:
    """faux serveur de jeu : accepte la connexion, répond au bot, crée sa voiture ou se tait comme en 0.10.1."""
    def __init__(self, accept):
        self.accept, self.requests, self.chat = accept, [], []
        self.s = socket.create_server(("127.0.0.1", 0))
        self.port = self.s.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                k, _ = self.s.accept()
            except OSError:
                return
            threading.Thread(target=self.client, args=(k,), daemon=True).start()

    def client(self, k):
        buf = b""
        while True:
            try:
                d = k.recv(65536)
            except OSError:
                return
            if not d:
                return
            buf += d
            while len(buf) >= 2 and len(buf) >= (n := struct.unpack_from("<H", buf)[0] + 2):
                msg, buf = buf[:n], buf[n:]
                if n < 5:
                    continue
                name, payload = msg[5:5 + msg[4]].decode(), msg[5 + msg[4]:]
                if name == "ClientConnectionRequest":
                    self.requests.append(t._parse_proto(payload))
                    if self.accept is None and 4 not in self.requests[-1]:
                        k.close()                             # refus dès la connexion
                        return
                    k.sendall(t._wrap("AssociateUDPSocketResponse", t._field_varint(2, 1)))
                elif name == "RequestPlayerCar" and self.accept:
                    k.sendall(t._wrap("ChangePlayerCarResponseEvent", t._field_bytes(1, b"\x18\x02") + t._field_bytes(3, b"\x08\x01")))
                elif name == "MultiplayerChatMessage":
                    self.chat.append(t._parse_proto(payload)[4][0].decode())


def _wait(cond, s=6.0):
    end = time.time() + s
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


@pytest.mark.parametrize("accept", [True, False, None])
def test_refused_car_falls_back_to_spectator(pkg, monkeypatch, accept):
    """serveur muet à la demande de voiture : le bot revient en spectateur, sinon il reste pilote."""
    sid = {True: 71, False: 70, None: 72}[accept]
    monkeypatch.setattr(t, "CAR_REPLY_S", 0.3)
    monkeypatch.setattr(t, "RECONNECT_S", 0.1)
    monkeypatch.setattr(t, "_read_active_config", lambda server_id=1: _cfg(("x", True)))
    g = _Server(accept)
    c = t._get_client(sid)
    c.update(host="127.0.0.1", port=g.port, steam_id="1", bot_name="Bot", running=True)
    th = threading.Thread(target=t._connect_loop, args=(sid,), daemon=True)
    th.start()
    try:
        if accept:
            assert _wait(lambda: c["car_gen"] == c["conn_gen"] > 0)
            time.sleep(0.6)
            assert len(g.requests) == 1 and not c["spectator"]
        else:
            assert _wait(lambda: len(g.requests) == 2 and c["connected"])
            assert 4 not in g.requests[0] and g.requests[1][4] == [1] and 12 not in g.requests[1]
            time.sleep(0.6)
            assert len(g.requests) == 2                       # en spectateur, pas de boucle de reconnexion
        t.send_chat("salut", sid)
        t.send_chat("\\kick 3", sid)
        assert _wait(lambda: len(g.chat) == 2)
        assert g.chat == (["salut", "\\kick 3"] if accept else ["[Bot] salut", "\\kick 3"])
        if not accept:                                        # serveur relancé : nouvel essai avec une voiture
            c["sock"].shutdown(socket.SHUT_RDWR)
            assert _wait(lambda: len(g.requests) >= 3) and 4 not in g.requests[2]
    finally:
        c["running"] = False
        g.s.close()
        th.join(3)


def test_empty_car_list_means_every_car(pkg):
    """aucune voiture dans la config = toutes autorisées par le jeu (config d'origine du panel) : le bot n'en présentait
    aucune, le serveur le refusait et il revenait en spectateur (essai d'installation neuve du 14/12/2026)."""
    assert t._bot_car({"Event": {"Cars": []}})["sha"] == _sha("x")
    assert t._bot_car({"Event": {}})["sha"] == _sha("x")
    assert t._bot_car(None) is None      # config illisible : rien à supposer
    c = t._build_connection_request({"steam_id": "1", "car_model": "z"}, {"Event": {"Cars": []}})
    assert c.endswith(t._field_str(9, "preset_x_mech_1") + t._field_bytes(12, _sha("x")))
