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

## Le partage avec systemd : tranché (19/12/2026, todo #7639)

Le panneau démarre, arrête et **crée** des conteneurs par l'API Docker : le serveur principal
(watchdog interne) et un conteneur par serveur additionnel (`app/services/server_docker.py`).
L'API fonctionne telle quelle sur le socket Podman — c'est l'intérêt de `podman-docker`, et c'est
mesuré sur le banc (`/version` → « Podman Engine 5.4.2 »).

**Décision : le panneau garde l'API ; il ne pilote pas systemd.** Trois raisons, toutes tirées du
code du panneau, pas d'une préférence :

1. **Le panneau est déjà le superviseur, et il le revendique.** `init_watchdog` lance un watchdog
   par serveur actif au démarrage du panneau ; `_resume_after_host_reboot` relance après un
   redémarrage de la machine les serveurs — et seulement ceux — que leur fichier d'état disait
   devoir tourner ; `_check_docker_restart_policy` **avertit** si le conteneur porte une politique
   de relance, parce qu'un second superviseur provoque un double lancement du serveur de jeu. Ce
   que systemd apporterait ici est donc déjà là, et mieux renseigné : systemd ne sait pas si un
   serveur est arrêté exprès, le panneau si.
2. **Piloter systemd depuis le conteneur du panneau coûterait l'isolement.** Il faudrait monter en
   écriture `~/.config/containers/systemd` et joindre le bus de session, c'est-à-dire le droit de
   lancer n'importe quelle unité du compte. Le garde-socket, lui, borne déjà l'API : `CONTAINERS=1`,
   `POST=1`, et `/images/json` refusé en 403 (vérifié sur le banc). On remplacerait une frontière
   étroite et éprouvée par une large.
3. **Le panneau est distribué** (licence PolyForm, installé par `docker compose` chez des tiers, et
   un mode Windows natif). Un chemin « systemd » serait un troisième `DEPLOY_MODE` à maintenir et à
   tester, pour un gain que le point 1 rend nul.

**Ce que cela coûte, et ce qu'on fait à la place :** les serveurs de jeu restent des conteneurs
ordinaires, sans unité. Le démarrage au boot et la relance sont déjà couverts (point 1). Reste le
journal, qui n'est pas au même endroit que celui de la pile : à la création du conteneur, demander
`HostConfig.LogConfig.Type = journald` (Podman le gère, le socket l'applique, rien à percer) met
les serveurs additionnels dans le même `journalctl --user` que les unités. **À éprouver avec le
reste de #7645**, pas avant : le panneau est en refonte.

Donc : Quadlet couvre **la pile de base** (garde-socket, panneau, serveur principal, réseau,
volumes) ; les serveurs additionnels restent créés par l'API. Et le serveur principal n'a ni
`[Install]` ni `Restart=` : voir l'en-tête de `ace-aceserver.container`, qui porte aussi l'angle
mort à corriger dans le code (`_check_docker_restart_policy` ne voit pas le côté systemd).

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
