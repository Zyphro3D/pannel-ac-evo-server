"""Formats des lignes de log du serveur de jeu lues par le panel.

Les regex existent en deux exemplaires (live_state.py pour l'état en direct, ace_tcp_client.py pour le
bot) : ce test vérifie que les deux reconnaissent les mêmes lignes et capturent la même chose.
Lignes = format du serveur 0.9.x (identifiants fictifs). À une mise à jour du jeu, ajouter les lignes
réelles de la nouvelle version (anonymisées) dans LINES : un test rouge = regex à corriger aux deux endroits.
"""
import pytest

from app.services import ace_tcp_client as tcp
from app.services import collisions, live_state, session_tracker

CAR = "4c1384235455c0d1-684cface53e6b58d"
CAR2 = "45a71af3e37f1857-ea48a6135e19399a"
STEAM = "76561190000000001"
TS = "[2026-10-24 18:30:00.555] "

LINES = {
    "connect": TS + f"[gameplay] [info] {STEAM} connected (true) on car ks_bmw_m4_gt3, with new carId {CAR}",
    "driver": TS + f"[server] [info] Car [{CAR}] #1 for driver Jean Testeur [{STEAM}]",
    "players": TS + "[server] [info] Server updated: 2 players",
    # Serveur 0.10 (27201407, lignes réelles anonymisées) : plus de « connected … on car … » ni de « Server updated »
    "driver_010": TS + f"[server] [info] Car [{CAR}] #1 for driver Jean Testeur [{STEAM}]",
    "creating_010": TS + f"[server] [info] [C:8|G:0] [ServerVehicleSystem][{CAR}] Creating Car (Jean Testeur\t{STEAM})",
    "bot_010": TS + "[server] [info] Car [0000000000000000-0000000000000000] #0 for driver Zyphro - Admin  []",
    "disconn_car": TS + f"[gameplay] [info] Disconnected carId {CAR}",
    # seule trace du départ sur le serveur 0.10 (relevé evotest du 10/12/2026)
    "disconn_car_010": TS + f"[server] [info] [C:2|G:0] [RemoteGameMode][{CAR}] disconnectCar",
    "newlap": TS + f"[gameplay] [info] New lap carId {CAR}: 02:08.232",
    "sector": TS + f"[gameplay] [info] [TimelineMessage] Split completed for car {CAR}: (41234 ms, splitindex 1) lap:3",
    "invalid": TS + f"[gameplay] [error] Couldn't create lap from opensplits (carId {CAR}): Splitcollection 1/3, split times: 2, ",
    "created": TS + "[gameplay] [info] TimeAttackRemote Qualifying created",
    "created_race": TS + "[gameplay] [info] InstantRaceRemote Race created",
    "last_lap": TS + "[gameplay] [info] WAIT_LAST_LAP: overtime: 10000",
    "end": TS + "[gameplay] [info] END_SESSION All cars ended",
    "reset_mode": TS + "[gameplay] [info] Changing GameMode. Alive Connections: 2",
    "reset_exit": TS + "[server] [info] OnExitGamemode",
    "reset_start": TS + "[server] [info] Start Server Zyphro GT3 Race",
    # format exe : « Collision between {} and {}, collider {}, damage {} » (GUID 8-4-4-4-12 ; ligne écrite avec -log_debug gameplay)
    "collision_car": TS + "[gameplay] [debug] Collision between 770fcbb6-371c-4541-8ed3-f538a0eb5af2 and "
                          "ff0399bc-a961-dbbc-63f8-b51418672f76, collider Car, damage true",
    "collision_wall": TS + "[gameplay] [debug] Collision between 770fcbb6-371c-4541-8ed3-f538a0eb5af2 and Wall, damage false",
}

# (regex de live_state, regex de ace_tcp_client, ligne)
PAIRS = [
    (live_state._RE_CONNECT, tcp._RE_CONNECT_LOG, "connect"),
    (live_state._RE_PLAYERS, tcp._RE_PLAYERS_LOG, "players"),
    (live_state._RE_DRIVER, tcp._RE_DRIVER_LOG, "driver"),
    (live_state._RE_DRIVER, tcp._RE_DRIVER_LOG, "driver_010"),
    (live_state._RE_DISCONN_CAR, tcp._RE_DISCONN_CAR_LOG, "disconn_car"),
    (live_state._RE_NEWLAP, tcp._RE_NEWLAP_LOG, "newlap"),
    (live_state._RE_SECTORC, tcp._RE_SECTOR_LOG, "sector"),
]


@pytest.mark.parametrize("rl, rt, key", PAIRS, ids=[p[2] for p in PAIRS])
def test_both_copies_agree(rl, rt, key):
    ml, mt = rl.search(LINES[key]), rt.search(LINES[key])
    assert ml and mt, f"{key} : ligne non reconnue ({'live_state' if not ml else 'ace_tcp_client'})"
    assert ml.groups() == mt.groups()


def test_connect_groups():
    m = live_state._RE_CONNECT.search(LINES["connect"])
    assert m.groups() == (STEAM, "ks_bmw_m4_gt3", CAR)


def test_driver_line():
    m = live_state._RE_DRIVER.search(LINES["driver"])
    assert m.groups() == (CAR, "1", "Jean Testeur", STEAM)
    mt = tcp._RE_DRIVER_LOG.search(LINES["driver"])
    assert mt.groups() == (CAR, "1", "Jean Testeur", STEAM)
    assert collisions.RE_CAR.search(LINES["driver"])


def test_lap_and_sector_values():
    assert live_state._RE_NEWLAP.search(LINES["newlap"]).group(2) == "02:08.232"
    assert live_state._RE_SECTORC.search(LINES["sector"]).groups() == (CAR, "41234", "1")
    assert tcp._RE_LAP_INVALID.search(LINES["invalid"]).group(1) == CAR


@pytest.mark.parametrize("key, rx", [
    ("created", session_tracker.RE_CREATED), ("created_race", session_tracker.RE_CREATED),
    ("last_lap", session_tracker.RE_LAST_LAP), ("end", session_tracker.RE_END),
    ("reset_mode", session_tracker.RE_RESET), ("reset_exit", session_tracker.RE_RESET),
    ("reset_start", session_tracker.RE_RESET),
])
def test_session_lines(key, rx):
    assert rx.search(LINES[key]), key


def test_version_mismatch_adapts_bot():
    line = TS + "[server] [error] Network Version Mismatch. Current: (Server:7, Protocol:9), Requested: (Server:6, Protocol:8)"
    c = {}
    tcp._on_version_mismatch(tcp._RE_VERSION_MISMATCH.search(line), c)
    assert (c["server_version"], c["protocol_version"]) == (7, 9)
    payload = tcp._build_connection_request({**c, "steam_id": STEAM, "car_model": "preset_x"}, {})
    assert bytes([0x28, 9, 0x30, 7]) in payload   # champ 5 = 9, champ 6 = 7
    default = tcp._build_connection_request({"steam_id": STEAM, "car_model": "preset_x"}, {})
    assert bytes([0x28, 8, 0x30, 6]) in default


def test_collision_lines():
    m = collisions.RE_COLLISION.search(LINES["collision_car"])
    assert m and m.group(3) == "Car" and m.group(5) == "true"
    m = collisions.RE_COLLISION.search(LINES["collision_wall"])
    assert m and m.group(4) == "Wall" and m.group(5) == "false"


def test_player_text_cannot_forge_a_game_event():
    """Un pseudo ou un message de chat qui contient une ligne de journal n'est pas reconnu comme un événement."""
    forged = TS + f"[server] [info] Chat from Troll [{STEAM}]: " + LINES["newlap"].replace(TS, "")
    assert tcp._RE_NEWLAP_LOG.search(forged) is None
    assert live_state._RE_NEWLAP.search(forged) is None
    nick = TS + f"[server] [info] Car [{CAR}] #1 for driver x " + "[gameplay] [info] END_SESSION All cars ended" + f" [{STEAM}]"
    assert session_tracker.RE_END.search(nick) is None


def test_server_commands_stay_out_of_public_chat_history():
    c = {"lb_lock": __import__("threading").Lock(), "chat_buffer": []}
    for text in ("\\admin motdepasse", "salut"):
        line = TS + f"[server] [info] Chat from Jean [{STEAM}]: {text}"
        tcp._on_chat_log(tcp._RE_CHAT_LOG.search(line), line, c)
    assert [m["text"] for m in c["chat_buffer"]] == ["salut"]


@pytest.fixture
def bot(monkeypatch):
    """Client du bot isolé ; bienvenue, contrôle d'inscription et Discord remplacés par un relevé."""
    sid = 990
    monkeypatch.setattr(tcp, "_flask_app", None)
    tcp._clients.pop(sid, None)
    c = tcp._get_client(sid)
    calls = []
    monkeypatch.setattr(tcp, "_send_welcome", lambda name, server_id: calls.append(("welcome", name)))
    from app.services import discord_notifier, registration_guard
    monkeypatch.setattr(registration_guard, "start", lambda *a, **k: calls.append(("guard", a[1])))
    monkeypatch.setattr(discord_notifier, "safe_notify", lambda fn, *a, **k: calls.append((fn.__name__, a[0])))

    class NowThread:
        def __init__(self, target, args=(), daemon=None):
            self.t, self.a = target, args
        def start(self):
            self.t(*self.a)
    monkeypatch.setattr(tcp.threading, "Thread", NowThread)

    class ManualTimer:
        """Minuterie déclenchée à la main (voir _elapse) : pas d'attente réelle dans les tests."""
        def __init__(self, delay, fn, args=()):
            self.fn, self.a, self.on = fn, args, True
        def start(self):
            pass
        def cancel(self):
            self.on = False
    monkeypatch.setattr(tcp.threading, "Timer", ManualTimer)
    yield sid, c, calls
    tcp._clients.pop(sid, None)


def _elapse(c):
    """Le délai de confirmation des départs est écoulé."""
    for t in list(c["leaving"].values()):
        if t.on:
            t.fn(*t.a)


def test_server_010_session_change_is_not_a_departure(bot):
    """0.10 : au changement de séance la voiture est détruite puis recréée aussitôt (essai T13 du 12/12/2026) ;
    le pilote était réaccueilli, avec un faux départ et une fausse arrivée sur Discord."""
    sid, c, calls = bot
    seen = set()
    tcp._process_log_line(LINES["driver_010"], seen, sid)
    joined = c["join_times"][STEAM]
    calls.clear()
    c["car_splits"][CAR] = [41234]
    for key in ("reset_mode", "created", "disconn_car_010", "creating_010", "driver_010"):
        tcp._process_log_line(LINES[key], seen, sid)
    _elapse(c)
    assert calls == [] and seen == {STEAM} and c["leaving"] == {}
    assert c["join_times"][STEAM] == joined and c["car_id_to_sid"][CAR] == STEAM
    assert CAR not in c["car_splits"]
    # un vrai départ après le changement de séance est toujours vu
    tcp._process_log_line(LINES["disconn_car_010"], seen, sid)
    assert calls == []
    _elapse(c)
    assert calls == [("notify_player_disconnect", "Jean Testeur")] and seen == set()


def test_server_010_join_and_leave_without_connect_line(bot):
    """0.10 : l'arrivée vient de « for driver », le départ de « Disconnected carId », le serveur vide remet à zéro."""
    sid, c, calls = bot
    seen = set()
    tcp._process_log_line(LINES["bot_010"], seen, sid)
    tcp._process_log_line(LINES["creating_010"], seen, sid)
    tcp._process_log_line(LINES["driver_010"], seen, sid)
    assert seen == {STEAM}
    assert ("welcome", "Jean Testeur") in calls and ("notify_player_join", "Jean Testeur") in calls
    assert c["car_id_to_sid"][CAR] == STEAM
    tcp._process_log_line(LINES["disconn_car"], seen, sid)
    assert ("notify_player_disconnect", "Jean Testeur") in calls
    assert seen == set() and c["car_id_to_sid"] == {}


def test_server_09_join_still_decided_by_connect_line(bot):
    """0.9 : une fois « connected » vu, « for driver » ne déclenche plus l'arrivée (elle garde sa voiture)."""
    sid, c, calls = bot
    seen = set()
    tcp._process_log_line(LINES["connect"], seen, sid)
    calls.clear(); seen.clear()
    tcp._process_log_line(LINES["driver"], seen, sid)
    assert calls == [] and seen == set()


def test_connexion_bot_envoie_le_mot_de_passe_pilote():
    """Serveur privé : le bot était refusé en boucle (« Wrong Driver Password: x != »)."""
    cfg = {"Server": {"DriverPassword": "zyphro010"}}
    payload = tcp._build_connection_request({"steam_id": STEAM, "car_model": "preset_x"}, cfg)
    assert bytes([0x08, 1, 0x12, 9]) + b"zyphro010" in payload   # champ 1 = Driver, champ 2 = mot de passe
    sans = tcp._build_connection_request({"steam_id": STEAM, "car_model": "preset_x"}, {})
    assert b"\x12" + bytes([9]) + b"zyphro010" not in sans and sans.find(b"\x08\x01\x28") > 0


def test_server_010_leave_on_disconnectcar_then_rejoin(bot):
    """0.10 : « disconnectCar » est le seul départ écrit ; sans lui, un pilote revenu n'est jamais réaccueilli."""
    sid, c, calls = bot
    seen = set()
    tcp._process_log_line(LINES["driver_010"], seen, sid)
    tcp._process_log_line(LINES["disconn_car_010"], seen, sid)
    _elapse(c)
    assert ("notify_player_disconnect", "Jean Testeur") in calls and seen == set()
    calls.clear()
    tcp._process_log_line(LINES["driver_010"], seen, sid)
    assert ("welcome", "Jean Testeur") in calls and seen == {STEAM}


def test_departure_counted_once_when_both_formats_are_written(bot):
    sid, c, calls = bot
    seen = {STEAM, "76561190000000001"}   # un second pilote reste : pas de remise à zéro entre les deux lignes
    tcp._process_log_line(LINES["driver_010"], seen, sid)
    tcp._process_log_line(LINES["disconn_car_010"], seen, sid)
    tcp._process_log_line(LINES["disconn_car"], seen, sid)
    _elapse(c)
    assert calls.count(("notify_player_disconnect", "Jean Testeur")) == 1


def test_disconnect_regexes_accept_both_formats():
    from app.services import lap_recovery
    for key in ("disconn_car", "disconn_car_010"):
        assert tcp._RE_DISCONN_CAR_LOG.search(LINES[key]).group(1) == CAR
        assert live_state._RE_DISCONN_CAR.search(LINES[key]).group(1) == CAR
        body = LINES[key].split("[info] ", 1)[1]
        assert lap_recovery._GONE.match(body).group(1) == CAR
    assert tcp._RE_DISCONN_CAR_LOG.search(TS + f"[server] [info] [RemoteGameMode][{CAR}] createCar") is None
