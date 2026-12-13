"""Le serveur de jeu ferme au bout de 0,5 s une connexion qui n'a rien envoyé."""
import socket
import threading
import time

from app.services import ace_tcp_client as bot

SID = 987


def test_demande_envoyee_des_l_ouverture_meme_si_le_paquet_est_lent_a_lire(monkeypatch):
    def lente(c, cfg=None):
        time.sleep(0.8)
        return b"DEMANDE"

    monkeypatch.setattr(bot, "_build_connection_request", lente)
    monkeypatch.setattr(bot, "_read_active_config", lambda sid: None)
    monkeypatch.setattr(bot, "RECONNECT_S", 0)
    with socket.create_server(("127.0.0.1", 0)) as srv:
        srv.settimeout(5)
        c = bot._get_client(SID)
        c.update(host="127.0.0.1", port=srv.getsockname()[1], steam_id="1", running=True, spectator=False)
        th = threading.Thread(target=bot._connect_loop, args=(SID,), daemon=True)
        th.start()
        try:
            conn, _ = srv.accept()
            with conn:
                conn.settimeout(0.5)               # délai du serveur de jeu
                assert conn.recv(64) == b"DEMANDE"
                c["running"] = False
        finally:
            c["running"] = False
            th.join(5)
            bot._clients.pop(SID, None)
