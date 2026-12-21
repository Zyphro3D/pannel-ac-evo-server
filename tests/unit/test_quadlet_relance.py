"""Garde-fou de relance sous Podman/Quadlet : le panneau dit ce qu'il ne peut pas vérifier.

Sous Quadlet, `HostConfig.RestartPolicy` reste « no » (la relance viendrait du `Restart=` de
l'unité systemd, hors de portée du panneau). Sans ce garde-fou, le contrôle passe en silence et
un `Restart=always` dans l'unité provoque le double lancement — voir #7645.
"""


def _verifier(monkeypatch, attrs):
    from app.services import process_manager as pm

    class Conteneur:
        def __init__(self):
            self.attrs = attrs

    monkeypatch.setattr(pm, "_get_aceserver_container", lambda _sid: Conteneur())
    sid = 981
    pm._get_server(sid)["container_name"] = "ace-server-981"   # serveur de test : pas en base
    pm._get_server(sid)["system_warnings"].clear()
    pm._check_docker_restart_policy(sid)
    return pm.get_system_warnings(sid)


def test_conteneur_quadlet_avertit_meme_si_la_politique_docker_est_no(monkeypatch):
    avertissements = _verifier(
        monkeypatch,
        {
            "Config": {"Labels": {"PODMAN_SYSTEMD_UNIT": "ace-aceserver.service"}},
            "HostConfig": {"RestartPolicy": {"Name": "no"}},
        },
    )
    assert len(avertissements) == 1, avertissements
    m = avertissements[0]
    assert "ace-aceserver.service" in m
    assert "[Install]" in m and "Restart=" in m
    assert "double lancement" in m


def test_conteneur_docker_ordinaire_sans_politique_ne_dit_rien(monkeypatch):
    assert _verifier(
        monkeypatch,
        {"Config": {"Labels": {}}, "HostConfig": {"RestartPolicy": {"Name": "no"}}},
    ) == []


def test_conteneur_docker_avec_politique_active_avertit_comme_avant(monkeypatch):
    avertissements = _verifier(
        monkeypatch,
        {"Config": {"Labels": {}}, "HostConfig": {"RestartPolicy": {"Name": "always"}}},
    )
    assert len(avertissements) == 1
    assert "restart='always'" in avertissements[0]


def test_avertissement_pose_une_seule_fois(monkeypatch):
    from app.services import process_manager as pm

    class Conteneur:
        attrs = {
            "Config": {"Labels": {"PODMAN_SYSTEMD_UNIT": "ace-aceserver.service"}},
            "HostConfig": {"RestartPolicy": {"Name": "no"}},
        }

    monkeypatch.setattr(pm, "_get_aceserver_container", lambda _sid: Conteneur())
    sid = 982
    pm._get_server(sid)["system_warnings"].clear()
    pm._check_docker_restart_policy(sid)
    pm._check_docker_restart_policy(sid)
    assert len(pm.get_system_warnings(sid)) == 1


# ── Journal commun sous Podman/Quadlet (#7645) ───────────────────────────────

def _reference(labels, log_type):
    from types import SimpleNamespace
    return SimpleNamespace(attrs={
        "Image": "sha256:img",
        "Mounts": [],
        "NetworkSettings": {"Networks": {"n": {}}},
        "Config": {"Image": "img", "Env": [], "Labels": labels},
        "HostConfig": {"LogConfig": {"Type": log_type}} if log_type else {},
    })


def _info(monkeypatch, labels, log_type):
    from types import SimpleNamespace
    from app.services import server_docker
    ref = _reference(labels, log_type)
    client = SimpleNamespace(containers=SimpleNamespace(get=lambda _n: ref))
    monkeypatch.setattr(server_docker, "_get_docker_client", lambda: client)
    return server_docker._inspect_reference_container()


def test_sous_quadlet_le_serveur_additionnel_journalise_comme_la_reference(monkeypatch):
    info = _info(monkeypatch, {"PODMAN_SYSTEMD_UNIT": "ace-aceserver.service"}, "journald")
    assert info["log_config"] == {"Type": "journald"}


def test_sous_docker_le_pilote_de_journal_n_est_pas_impose(monkeypatch):
    # rien ne change pour les installations Docker : le pilote par défaut reste celui du démon
    assert _info(monkeypatch, {"com.docker.compose.project": "ace"}, "json-file")["log_config"] is None


def test_reference_sans_pilote_de_journal_connu(monkeypatch):
    assert _info(monkeypatch, {"PODMAN_SYSTEMD_UNIT": "ace-aceserver.service"}, "")["log_config"] is None
