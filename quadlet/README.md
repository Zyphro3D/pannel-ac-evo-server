# Unités Quadlet — panneau ACE EVO

Même pile que `docker-compose.yml`, décrite en unités systemd. Quadlet (livré avec Podman ≥ 4.4) en
engendre un service par conteneur : démarrage au boot, surveillance, journal et relance par systemd,
sans démon ni orchestrateur en plus, et **sans privilège** (rootless).

Essayé sur une VM Debian 13 dédiée (Podman 5.4). Le `docker-compose.yml` reste le mode
d'installation en service.

## Poser la pile

```bash
# le dépôt doit être dans le HOME du compte qui porte les conteneurs : ~/pannel-ac-evo-server
mkdir -p ~/.config/containers/systemd
cp ~/pannel-ac-evo-server/quadlet/*.{build,container,network,volume} ~/.config/containers/systemd/
systemctl --user enable --now podman.socket     # le socket que le garde-socket protège
systemctl --user daemon-reload
systemctl --user start ace-panel                # entraîne le garde-socket et construit l'image
```

Contrôle : `systemctl --user status ace-panel ace-dockerproxy`, `podman ps`,
puis `curl http://127.0.0.1:4300/`.

Le serveur de jeu : `systemctl --user start ace-aceserver` (il n'est pas relancé tout seul, voir
ci-dessous).

## Ce qui change par rapport au compose

| Compose | Quadlet | Pourquoi |
|---|---|---|
| socket du démon Docker | `%t/podman/podman.sock` | socket Podman du compte, pas d'un démon root |
| `depends_on` | `Requires=` + `After=` | porte aussi à l'arrêt, pas seulement au démarrage |
| `internal: true` | `[Network] Internal=true` | identique |
| `security_opt: seccomp:unconfined` | `PodmanArgs=--security-opt seccomp=unconfined` | pas de clé dédiée dans Quadlet |
| `init: true` | `RunInit=true` | identique |
| `${PANEL_PORT}` dans les ports | port fixé dans l'unité | **Quadlet n'interpole pas** |
| montage de `docker-compose.override.yml` | **supprimé** | ce fichier ne sert qu'à Compose |
| volumes `panel_data`, `wine_prefix`, `steamcmd` | `.volume` avec `VolumeName=` | sinon Podman préfixe `systemd-` |

## Le point ouvert, et il est réel

Le panneau démarre, arrête et **crée** des conteneurs par l'API Docker : le serveur principal
(watchdog interne) et un conteneur par serveur additionnel (`app/services/server_docker.py`).
L'API fonctionne telle quelle sur le socket Podman — c'est justement l'intérêt de
`podman-docker`. Mais un conteneur créé ou arrêté par l'API vit **hors de systemd** : il n'a pas
d'unité, donc ni démarrage au boot, ni relance, ni journal au même endroit.

Deux suites possibles, à trancher avant de porter pour de bon :

1. **Le panneau pilote les unités** (`systemctl --user start|stop ace-aceserver`, et une unité
   engendrée par serveur additionnel) : on gagne la surveillance systemd partout, le panneau perd
   son chemin Docker commun avec l'installation Windows.
2. **Le panneau garde l'API** : rien à changer dans le code, mais les serveurs de jeu restent des
   conteneurs ordinaires et seul le panneau, lui, profite de systemd.

Tant que ce choix n'est pas fait, ces unités couvrent la pile de base (garde-socket, panneau,
serveur principal) et pas les serveurs additionnels.

## Ce qui a été éprouvé sur le banc (19/12/2026)

Construction par les unités `.build`, démarrage, redémarrage complet de la machine, puis mesure :

- `ace-dockerproxy` et `ace-panel` : conteneurs **sains**, `GET /` du panneau en **200** ;
- **le point qui comptait** — depuis le conteneur du panneau, à travers le garde-socket :
  `/_ping` répond `OK`, `/version` annonce **« Podman Engine 5.4.2 »**, `/containers/json` liste
  bien les conteneurs, et `/images/json` est **refusé en 403**. L'API Docker du panneau fonctionne
  donc telle quelle sur Podman, et la restriction du garde-socket tient toujours ;
- `ace-aceserver` : image Wine construite (2,4 Go), conteneur démarré avec `seccomp=unconfined` et
  `init=true`, qui attend les fichiers du jeu comme prévu quand SteamCMD n'a pas encore tourné ;
- après un **redémarrage de la machine**, les trois services reviennent seuls, les ports du serveur
  de jeu (8081, 9700/tcp, 9700/udp) compris.

Piège mesuré, réglé côté hôte : **Podman refuse les noms d'images courts d'un dépôt tiers.**
`FROM ich777/winehq-baseimage@sha256:…` échoue (« short-name did not resolve to an alias ») alors
que `python:3.11-slim` passe — Debian fournit des alias pour les images officielles, pas pour les
autres, et Docker sous-entend `docker.io`. Le réglage se fait par
`/etc/containers/registries.conf.d/00-docker-io.conf` (`unqualified-search-registries`). **Plus
propre encore** : qualifier complètement le `FROM` du `Dockerfile.aceserver`
(`docker.io/ich777/winehq-baseimage@sha256:…`), ce qui vaut aussi sous Docker — à décider avec le
reste du portage.
