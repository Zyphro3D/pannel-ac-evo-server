"""Sous Podman, install.sh règle le socket et la relance par .env ; sous Docker rien ne doit changer."""
import re
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
COMPOSE = (RACINE / "docker-compose.yml").read_text(encoding="utf-8")


def _rendu(env):
    return re.sub(r"\$\{(\w+):-([^}]*)\}", lambda m: env.get(m[1]) or m[2], COMPOSE)


def test_sans_reglage_le_compose_reste_celui_de_docker():
    rendu = _rendu({})
    assert "- /var/run/docker.sock:/var/run/docker.sock:ro" in rendu
    assert rendu.count("restart: unless-stopped") == 2


def test_podman_monte_son_socket_et_relance_toujours():
    rendu = _rendu({"CONTAINER_SOCK": "/run/podman/podman.sock", "CONTAINER_RESTART": "always"})
    assert "- /run/podman/podman.sock:/var/run/docker.sock:ro" in rendu
    assert rendu.count("restart: always") == 2
    assert 'restart: "no"' in rendu   # le serveur de jeu n'est relancé que par le panel


def test_les_deux_installeurs_posent_les_deux_reglages():
    for script in ("install.sh", "install.ps1"):
        texte = (RACINE / script).read_text(encoding="utf-8")
        assert "CONTAINER_SOCK=" in texte and "CONTAINER_RESTART=always" in texte, script


def test_identifiant_d_image_reconnu_sous_les_deux_moteurs():
    # Podman ne met pas « sha256: » : l'ancien motif sautait signature et retour arrière sans rien dire.
    motifs = re.findall(r"\$_ -match '(\^\(sha256[^']+)'", (RACINE / "install.ps1").read_text(encoding="utf-8"))
    assert len(motifs) == 2
    for motif in motifs:
        assert re.match(motif, "sha256:" + "a" * 64) and re.match(motif, "a" * 64)
        assert not re.match(motif, "Error: no such object")
