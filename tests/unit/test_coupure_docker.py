"""Coupure avec Docker pendant le suivi du journal : reprise des tours manqués au retour."""
import sys
import types


def test_tours_manques_relus_apres_une_coupure(monkeypatch):
    from app.services import ace_tcp_client as tcp
    c = tcp._get_client(995)
    c["running"] = True
    etats = iter([RuntimeError("503"), RuntimeError("503"), None])
    reprises = []

    class Conteneur:
        def logs(self, **k):
            c["running"] = False
            return iter(())

    class Conteneurs:
        def get(self, _nom):
            e = next(etats)
            if e:
                raise e
            return Conteneur()

    class Minuteur:
        def __init__(self, _delai, f, args):
            reprises.append((f, args))

        def start(self):
            pass
    faux = types.SimpleNamespace(from_env=lambda **k: types.SimpleNamespace(containers=Conteneurs()))
    monkeypatch.setitem(sys.modules, "docker", faux)
    monkeypatch.setattr(tcp.time, "sleep", lambda s: None)
    monkeypatch.setattr(tcp.threading, "Timer", Minuteur)
    tcp._log_tail_docker(995)
    assert reprises == [(tcp._recover_past_laps, (995,))]      # une seule reprise, après deux échecs
