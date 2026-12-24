#!/usr/bin/env bash
# Installation et mise à jour du panel AC EVO sous Linux (Docker).
#
#   curl -fsSL https://raw.githubusercontent.com/Zyphro3D/pannel-ac-evo-server/master/install.sh | sudo bash
#
# Relancer la même commande met le panel à jour : réglages (.env), base de données, fichiers du jeu
# et configurations sont conservés. Fait tout ce qui était manuel : Docker (proposé s'il manque),
# téléchargement de la dernière release (sans git, signature et empreinte vérifiées), fichier
# override, construction et démarrage, attente que le panel réponde. Aucun secret n'est écrit dans
# un fichier de réglages : le panel génère sa clé de session et le mot de passe du premier accès
# à son premier démarrage (data/secret.key, data/premier-acces.txt), sauf si --superadmin-password
# ou --admin-password en imposent un.
# Le serveur de jeu se télécharge ensuite depuis le panel (SteamCMD est installé automatiquement).
# Installe aussi l'agent de mise à jour (service systemd) : le bouton « Mettre à jour » du panel
# relance ce script avec --from-panel. Une mise à jour qui échoue revient à la version précédente.
#
# Moteur de conteneurs : --docker, --podman ou --portainer. Sans l'un de ces mots, le script
# reprend le moteur de l'installation déjà en place, et sinon il pose la question.
#
# Options : --dir DOSSIER    dossier d'installation (défaut : /opt/pannel-ac-evo-server)
#           --version vX.Y.Z version à installer (défaut : la dernière release)
#           --source FICHIER archive locale au lieu du téléchargement (tests)
#           --yes            installe Docker sans poser la question s'il manque
#           --port PORT      port d'écoute du panel (défaut : 4300)
#           --url URL        URL publique du panel, pour les liens des emails
#           --superadmin-password MDP  mot de passe du superadmin (défaut : généré par le panel)
#           --admin-password MDP       crée aussi un compte admin avec ce mot de passe
#           --from-panel     mise à jour demandée depuis le panel (lancé par l'agent, pas à la main)
#           --docker         moteur Docker (installé depuis son dépôt officiel s'il manque)
#           --podman         moteur Podman, sans démon (installé s'il manque)
#           --lang fr|en     langue des messages (défaut : celle de la machine, anglais sinon)
#           --portainer      n'installe aucun moteur : prépare les fichiers et s'arrête, pour que
#                            la pile soit lancée depuis Portainer (qui pilote Docker ou Podman)
set -euo pipefail

# Le script remplace son propre fichier pendant une mise à jour : bash lit le script au fil de
# l'exécution, on travaille donc sur une copie.
if [ -f "$0" ] && [ -z "${ACE_PANEL_SELF:-}" ]; then
    self="$(mktemp)"
    cp "$0" "$self"
    ACE_PANEL_SELF="$self" exec bash "$self" "$@"
fi

REPO="Zyphro3D/pannel-ac-evo-server"
DIR="/opt/pannel-ac-evo-server"
VERSION=""
SOURCE=""
YES=0
FROM_PANEL=0
ENGINE_OPT=""        # --docker, --podman ou --portainer ; vide = on déduit puis on demande
ENGINE=""            # moteur retenu : docker ou podman
CTR=""               # commande du moteur
COMPOSE=""           # commande compose du moteur
UNIT="ace-evo-panel-update"
OPT_PORT=""
OPT_URL=""
OPT_SUPERADMIN_PW=""
OPT_ADMIN_PW=""

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m ✓\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m !\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m ✗\033[0m %s\n' "$*" >&2; status error "$*"; exit 1; }

# Langue des messages : français si la machine est réglée en français, anglais sinon ; --lang fr|en
# l'impose. t "texte français" "english text" rend celui qui convient.
case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in fr*) LANGUE=fr ;; *) LANGUE=en ;; esac
t() { if [ "$LANGUE" = fr ]; then printf '%s' "$1"; else printf '%s' "$2"; fi; }

while [ $# -gt 0 ]; do
    case "$1" in
        --dir)        DIR="${2:?--dir $(t 'attend un dossier' 'expects a folder')}"; shift 2 ;;
        --version)    VERSION="${2:?--version $(t 'attend vX.Y.Z' 'expects vX.Y.Z')}"; shift 2 ;;
        --source)     SOURCE="${2:?--source $(t 'attend une archive .zip' 'expects a .zip archive')}"; shift 2 ;;
        --yes|-y)     YES=1; shift ;;
        --from-panel) FROM_PANEL=1; YES=1; shift ;;
        --docker)     ENGINE_OPT=docker; shift ;;
        --podman)     ENGINE_OPT=podman; shift ;;
        --portainer)  ENGINE_OPT=portainer; shift ;;
        --lang)       case "${2:-}" in fr|en) LANGUE="$2" ;; *) printf '%s\n' "--lang fr|en" >&2; exit 1 ;; esac; shift 2 ;;
        --port)       OPT_PORT="${2:?--port $(t 'attend un numéro de port' 'expects a port number')}"; shift 2 ;;
        --url)        OPT_URL="${2:?--url $(t 'attend une URL' 'expects a URL')}"; shift 2 ;;
        --superadmin-password) OPT_SUPERADMIN_PW="${2:?--superadmin-password $(t 'attend un mot de passe' 'expects a password')}"; shift 2 ;;
        --admin-password)      OPT_ADMIN_PW="${2:?--admin-password $(t 'attend un mot de passe' 'expects a password')}"; shift 2 ;;
        -h|--help)    sed -n '2,19p' "${ACE_PANEL_SELF:-$0}" 2>/dev/null || true; exit 0 ;;
        *) printf '%s %s\n' "$(t 'Option inconnue :' 'Unknown option:')" "$1" >&2; exit 1 ;;
    esac
done

# Avancement lu par la page « Mise à jour du panel » (mode --from-panel). Le dossier update/ est
# accessible en écriture au panel : écriture dans un fichier temporaire créé ici puis renommé
# (un lien symbolique posé à la place de status.json serait remplacé, pas suivi).
status() {
    [ "$FROM_PANEL" -eq 1 ] || return 0
    local tmp msg
    tmp="$(mktemp "$DIR/update/.status.XXXXXX")" || return 0
    msg="$(printf '%s' "${2:-}" | tr -d '"\\' | tr '\n' ' ' | cut -c1-300)"
    printf '{"phase": "%s", "message": "%s", "version": "%s", "updated_at": %s}\n' \
        "$1" "$msg" "${VERSION#v}" "$(date +%s)" > "$tmp"
    chmod 644 "$tmp"
    mv -f "$tmp" "$DIR/update/status.json"
}

[ "$(id -u)" -eq 0 ] || die "$(t "À lancer en root : curl -fsSL https://raw.githubusercontent.com/$REPO/master/install.sh | sudo bash" "Run this as root: curl -fsSL https://raw.githubusercontent.com/$REPO/master/install.sh | sudo bash")"

if [ "$FROM_PANEL" -eq 1 ]; then
    exec >>"$DIR/update.log" 2>&1
    echo "──── $(date '+%F %T') mise à jour demandée depuis le panel"
    # Demande déposée par le panel : seule une version au format X.Y.Z est acceptée, et elle est
    # consommée tout de suite (l'agent ne se redéclenche pas en boucle si quelque chose échoue)
    req="$(head -c 4096 "$DIR/update/request.json" 2>/dev/null || true)"
    rm -f "$DIR/update/request.json"
    v="$(printf '%s' "$req" | grep -oE '"version": *"[0-9]+\.[0-9]+\.[0-9]+"' | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' || true)"
    [ -n "$v" ] || die "$(t "Demande de mise à jour illisible" "Unreadable update request")"
    VERSION="v$v"
    SOURCE=""
fi

# Question posée sur le terminal même quand le script arrive par « curl | bash » (stdin = le script)
ask_yes() {
    [ "$YES" -eq 1 ] && return 0
    [ -r /dev/tty ] || return 1
    local answer
    printf '%s %s ' "$1" "$(t '[O/n]' '[Y/n]')" > /dev/tty
    read -r answer < /dev/tty || return 1
    case "$answer" in ""|o|O|oui|y|Y|yes) return 0 ;; *) return 1 ;; esac
}

pkg_install() {
    if command -v apt-get >/dev/null; then apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" >/dev/null
    elif command -v dnf >/dev/null; then dnf install -y -q "$@" >/dev/null
    else die "$(t "Installez d'abord : $*" "Install these first: $*")"; fi
}

# Docker depuis son dépôt officiel (apt ou dnf), clé de signature contrôlée par son empreinte :
# aucun script n'est téléchargé puis exécuté en root (au contraire de « curl get.docker.com | sh »).
# Empreintes publiées par Docker (docs.docker.com/engine/install/debian et /fedora).
DOCKER_FPR_APT="9DC858229FC7DD38854AE2D88D81803C0EBFCD88"
DOCKER_FPR_RPM="060A61C51B558A7F742B77AAC52FEB6B621E9F35"
DOCKER_DOC="https://docs.docker.com/engine/install/"

# $1 = URL de la clé, $2 = empreinte attendue, $3 = destination. Le fichier doit contenir
# exactement une clé principale, celle de Docker : sinon rien n'est installé.
docker_key() {
    if ! command -v gpg >/dev/null; then
        if command -v apt-get >/dev/null; then pkg_install gnupg; else pkg_install gnupg2; fi
    fi
    local k fpr
    k="$(mktemp)"
    curl -fsSL "$1" -o "$k" || { rm -f "$k"; die "$(t "Clé de Docker introuvable : $1" "Docker key not found: $1")"; }
    fpr="$(gpg --show-keys --with-colons "$k" 2>/dev/null | awk -F: '/^pub/{p=1; next} p && /^fpr/{print $10; p=0}' || true)"
    [ "$fpr" = "$2" ] || { rm -f "$k"; die "$(t "Clé de Docker inattendue (empreinte ${fpr:-illisible}) : installation arrêtée." "Unexpected Docker key (fingerprint ${fpr:-unreadable}): installation stopped.")"; }
    install -m 0644 "$k" "$3"
    rm -f "$k"
}

install_docker() {
    [ -r /etc/os-release ] || die "$(t "Système non reconnu : installez Docker ($DOCKER_DOC) puis relancez ce script." "Unrecognised system: install Docker ($DOCKER_DOC), then run this script again.")"
    # Lu dans un sous-shell : os-release définit aussi VERSION, qui est la version du panel ici
    local os codename ID ID_LIKE VERSION_CODENAME UBUNTU_CODENAME
    ID="$(. /etc/os-release && printf '%s' "${ID:-}")"
    ID_LIKE="$(. /etc/os-release && printf '%s' "${ID_LIKE:-}")"
    VERSION_CODENAME="$(. /etc/os-release && printf '%s' "${VERSION_CODENAME:-}")"
    UBUNTU_CODENAME="$(. /etc/os-release && printf '%s' "${UBUNTU_CODENAME:-}")"
    say "$(t "Installation de Docker depuis download.docker.com" "Installing Docker from download.docker.com")"
    if command -v apt-get >/dev/null; then
        case "$ID $ID_LIKE" in
            *ubuntu*) os=ubuntu; codename="${UBUNTU_CODENAME:-$VERSION_CODENAME}" ;;
            *debian*|*raspbian*) os=debian; codename="$VERSION_CODENAME" ;;
            *) die "$(t "Distribution $ID non prise en charge ici : installez Docker ($DOCKER_DOC) puis relancez ce script." "Distribution $ID is not handled here: install Docker ($DOCKER_DOC), then run this script again.")" ;;
        esac
        [ -n "$codename" ] || die "$(t "Version de $ID inconnue : installez Docker ($DOCKER_DOC) puis relancez ce script." "Unknown $ID version: install Docker ($DOCKER_DOC), then run this script again.")"
        install -m 0755 -d /etc/apt/keyrings
        docker_key "https://download.docker.com/linux/$os/gpg" "$DOCKER_FPR_APT" /etc/apt/keyrings/docker.asc
        printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/%s %s stable\n' \
            "$(dpkg --print-architecture)" "$os" "$codename" > /etc/apt/sources.list.d/docker.list
    elif command -v dnf >/dev/null; then
        case "$ID $ID_LIKE" in
            fedora*) os=fedora ;;
            rhel*) os=rhel ;;
            *rhel*|*centos*|*fedora*) os=centos ;;
            *) die "$(t "Distribution $ID non prise en charge ici : installez Docker ($DOCKER_DOC) puis relancez ce script." "Distribution $ID is not handled here: install Docker ($DOCKER_DOC), then run this script again.")" ;;
        esac
        install -m 0755 -d /etc/pki/rpm-gpg
        docker_key "https://download.docker.com/linux/$os/gpg" "$DOCKER_FPR_RPM" /etc/pki/rpm-gpg/docker-ce.gpg
        cat > /etc/yum.repos.d/docker-ce.repo <<EOF
[docker-ce-stable]
name=Docker CE Stable - \$basearch
baseurl=https://download.docker.com/linux/$os/\$releasever/\$basearch/stable
enabled=1
gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/docker-ce.gpg
EOF
    else
        die "$(t "Ni apt ni dnf : installez Docker ($DOCKER_DOC) puis relancez ce script." "Neither apt nor dnf: install Docker ($DOCKER_DOC), then run this script again.")"
    fi
    pkg_install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
}

# ── 1. Prérequis ─────────────────────────────────────────────────────────────
for tool in curl unzip; do
    command -v "$tool" >/dev/null || { say "$(t "Installation de $tool" "Installing $tool")"; pkg_install "$tool"; }
done

# Le bouton « Mettre à jour » du panel relance ce script avec --from-panel : il attend une pile
# déployée à la fin, et la page d'avancement lirait un « done » trompeur si on s'était arrêté avant
# de démarrer quoi que ce soit.
[ "$FROM_PANEL" -eq 1 ] && [ "$ENGINE_OPT" = portainer ] && \
    die "$(t "--portainer ne va pas avec --from-panel : en mode Portainer c'est vous qui déployez la pile." "--portainer cannot be used with --from-panel: in Portainer mode you deploy the stack yourself.")"

# Moteur de conteneurs. Ordre volontaire : le mot donné au lancement d'abord, puis le moteur de
# l'installation DÉJÀ EN PLACE (une mise à jour, y compris celle lancée par le panel avec
# --from-panel, ne doit jamais changer de moteur ni poser de question), puis la question, et en
# dernier ce qui est présent sur la machine.

# Nom de la commande compose du moteur, ou rien s'il n'en a pas. « podman compose » délègue à un
# programme externe : seul Docker Compose v2 convient. podman-compose est refusé (mesuré sur la
# 1.3.0 de Debian 13, 21/12/2026) : il n'accepte pas le fichier override vide, continue après une
# construction ratée, et garde l'ancien conteneur quand seule l'image a changé — une mise à jour
# passerait pour réussie en laissant l'ancien panel en place.
export PODMAN_COMPOSE_WARNING_LOGS=false
compose_cmd_for() {
    case "$1" in
        docker) docker compose version >/dev/null 2>&1 && printf 'docker compose' ;;
        podman)
            podman compose version 2>/dev/null | grep -qiE 'docker compose version v?([2-9]|[1-9][0-9])\.' \
                && printf 'podman compose' ;;
    esac
    return 0
}

# Docker Compose v2 seul, sans Docker : paquet « docker-compose » (Debian 13, Fedora) ou
# « docker-compose-v2 » (Ubuntu). La v1 des distributions plus anciennes est écartée. Sans les
# paquets recommandés, qui amèneraient la commande docker sur une machine voulue sans Docker.
install_compose_v2() {
    local p v
    if command -v apt-get >/dev/null; then
        apt-get update -qq
        for p in docker-compose docker-compose-v2; do
            v="$(LC_ALL=C apt-cache policy "$p" 2>/dev/null | awk '/Candidate:/{print $2}')"
            case "$v" in ""|"(none)"|1.*) continue ;; esac
            DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "$p" >/dev/null && return 0
        done
    elif command -v dnf >/dev/null; then
        dnf install -y -q --setopt=install_weak_deps=False docker-compose >/dev/null && return 0
    fi
    return 1
}

# Un moteur porte-t-il déjà cette installation ? (conteneur du panel connu de lui)
engine_has_panel() { command -v "$1" >/dev/null 2>&1 && "$1" inspect ace-panel >/dev/null 2>&1; }

if [ -n "$ENGINE_OPT" ]; then
    ENGINE="$ENGINE_OPT"
elif engine_has_panel docker; then
    ENGINE=docker; say "$(t "Installation existante sous Docker : on continue avec Docker." "Existing installation runs on Docker: carrying on with Docker.")"
elif engine_has_panel podman; then
    ENGINE=podman; say "$(t "Installation existante sous Podman : on continue avec Podman." "Existing installation runs on Podman: carrying on with Podman.")"
elif [ "$YES" -eq 0 ] && [ -r /dev/tty ]; then
    if [ "$LANGUE" = fr ]; then
        printf '\nAvec quoi faire tourner le panel ?\n' > /dev/tty
        printf '  1) Docker      (le plus répandu, installé au besoin)\n' > /dev/tty
        printf '  2) Podman      (sans démon, installé au besoin)\n' > /dev/tty
        printf '  3) Portainer   (vous lancez la pile vous-même : rien ne sera installé)\n' > /dev/tty
        printf 'Votre choix [1] : ' > /dev/tty
    else
        printf '\nWhat should run the panel?\n' > /dev/tty
        printf '  1) Docker      (the most common, installed if needed)\n' > /dev/tty
        printf '  2) Podman      (no daemon, installed if needed)\n' > /dev/tty
        printf '  3) Portainer   (you start the stack yourself: nothing will be installed)\n' > /dev/tty
        printf 'Your choice [1]: ' > /dev/tty
    fi
    read -r _choix < /dev/tty || _choix=""
    case "${_choix:-1}" in
        1|docker)    ENGINE=docker ;;
        2|podman)    ENGINE=podman ;;
        3|portainer) ENGINE=portainer ;;
        *) die "$(t "Choix non reconnu : $_choix (attendu 1, 2 ou 3, ou --docker / --podman / --portainer)." "Unknown choice: $_choix (expected 1, 2 or 3, or --docker / --podman / --portainer).")" ;;
    esac
elif command -v docker >/dev/null 2>&1; then ENGINE=docker
elif command -v podman >/dev/null 2>&1; then ENGINE=podman
else ENGINE=docker
fi

if [ "$ENGINE" = portainer ]; then
    # Portainer n'est pas un moteur : c'est une interface qui pilote Docker ou Podman. On ne touche
    # donc à aucun moteur, et surtout on ne démarre rien : les fichiers sont préparés, puis le
    # script s'arrête et dit quoi importer. PORTAINER_ONLY est relu à la fin (section démarrage).
    PORTAINER_ONLY=1
    for e in docker podman; do command -v "$e" >/dev/null 2>&1 && { ENGINE="$e"; break; }; done
    [ "$ENGINE" = portainer ] && die "$(t "Ni Docker ni Podman sur cette machine : Portainer a besoin de l'un des deux. Installez-en un, ou relancez avec --docker / --podman." "Neither Docker nor Podman on this machine: Portainer needs one of them. Install one, or run again with --docker / --podman.")"
    say "$(t "Mode Portainer : rien ne sera installé ni démarré ($ENGINE sert seulement à lire l'existant)." "Portainer mode: nothing will be installed or started ($ENGINE is only used to read what is already there).")"
else
    PORTAINER_ONLY=0
fi

CTR="$ENGINE"
if ! command -v "$CTR" >/dev/null 2>&1; then
    warn "$(t "$CTR n'est pas installé." "$CTR is not installed.")"
    case "$ENGINE" in
        docker)
            if ask_yes "$(t "Installer Docker maintenant (dépôt officiel de Docker) ?" "Install Docker now (Docker's official repository)?")"; then install_docker
            else die "$(t "Docker est nécessaire : $DOCKER_DOC puis relancez ce script." "Docker is required: $DOCKER_DOC, then run this script again.")"; fi ;;
        podman)
            if ask_yes "$(t "Installer Podman maintenant (paquets de votre distribution) ?" "Install Podman now (your distribution's packages)?")"; then
                pkg_install podman
                command -v podman >/dev/null 2>&1 || die "$(t "Podman reste introuvable après installation." "Podman is still missing after installation.")"
            else die "$(t "Podman est nécessaire : https://podman.io/docs/installation puis relancez ce script." "Podman is required: https://podman.io/docs/installation, then run this script again.")"; fi ;;
    esac
fi

COMPOSE="$(compose_cmd_for "$ENGINE")"
if [ -z "$COMPOSE" ]; then
    warn "$(t "$CTR est là, mais sa commande « compose » manque." "$CTR is there, but its 'compose' command is missing.")"
    if [ "$ENGINE" = podman ] && ask_yes "$(t "Installer Docker Compose v2 maintenant (l'outil seul, sans Docker) ?" "Install Docker Compose v2 now (the tool alone, without Docker)?")"; then
        install_compose_v2 || true
        COMPOSE="$(compose_cmd_for podman)"
    fi
    [ "$ENGINE" != podman ] || [ -n "$COMPOSE" ] || \
        die "$(t "« podman compose » avec Docker Compose v2 est nécessaire (Podman 4.7 ou plus ; podman-compose ne convient pas) : https://docs.docker.com/compose/install/standalone/ puis relancez ce script." "'podman compose' with Docker Compose v2 is required (Podman 4.7 or later; podman-compose will not do): https://docs.docker.com/compose/install/standalone/, then run this script again.")"
    [ -n "$COMPOSE" ] || die "$(t "« $CTR compose » est nécessaire et reste introuvable." "'$CTR compose' is required and still missing.")"
fi

if [ "$ENGINE" = docker ]; then
    $CTR info >/dev/null 2>&1 || { systemctl enable --now docker >/dev/null 2>&1 || true; }
fi
$CTR info >/dev/null 2>&1 || die "$(t "Le moteur $CTR ne répond pas ($CTR info)." "The $CTR engine does not answer ($CTR info).")"

# Podman n'a pas de démon, donc « podman info » répond même sans socket d'API — mais
# « podman compose » délègue à docker-compose, qui parle à l'API par /run/podman/podman.sock.
# Sans ce socket la construction échoue sur « check if the path is correct and if the daemon is
# running » (mesuré sur le banc le 21/12/2026). Le panneau lui-même parle à cette API : on l'active.
if [ "$ENGINE" = podman ]; then
    [ -S /run/podman/podman.sock ] || systemctl enable --now podman.socket >/dev/null 2>&1 || true
    if [ ! -S /run/podman/podman.sock ]; then
        die "$(t "L'API de Podman n'écoute pas sur /run/podman/podman.sock (systemctl enable --now podman.socket) : la construction et le panneau en ont besoin." "The Podman API is not listening on /run/podman/podman.sock (systemctl enable --now podman.socket): the build and the panel both need it.")"
    fi
    ok "$(t "API Podman présente (/run/podman/podman.sock)" "Podman API present (/run/podman/podman.sock)")"
    # Sans démon, rien ne relance les conteneurs au démarrage de la machine : c'est ce service, et il
    # ne reprend que ceux en « restart: always » (voir CONTAINER_RESTART plus bas).
    [ "$PORTAINER_ONLY" -eq 1 ] || systemctl enable podman-restart.service >/dev/null 2>&1 || \
        warn "$(t "podman-restart.service introuvable : le panel ne reviendra pas seul après un redémarrage de la machine." "podman-restart.service not found: the panel will not come back by itself after a reboot.")"
    # Conteneur LXC non privilégié (Proxmox) : Podman y range le réseau des conteneurs dans
    # /run/user/0, effacé à la fermeture de la session root. La mise à jour suivante échouait alors,
    # retour arrière compris (« open container netns », mesuré le 21/12/2026). On garde ce dossier.
    if [ "$PORTAINER_ONLY" -eq 0 ] && ! grep -q 4294967295 /proc/self/uid_map; then
        loginctl enable-linger root || warn "$(t "loginctl enable-linger root a échoué : les mises à jour du panel risquent d'échouer dans ce conteneur LXC." "loginctl enable-linger root failed: panel updates may fail in this LXC container.")"
    fi
fi
ok "$CTR $($CTR version --format '{{.Server.Version}}' 2>/dev/null || $CTR --version) — $(t 'compose :' 'compose:') $COMPOSE"

# ── 2. Récupération et vérification du panel ─────────────────────────────────
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"; [ -n "${ACE_PANEL_SELF:-}" ] && rm -f "$ACE_PANEL_SELF"' EXIT
status download "$(t "Téléchargement de $VERSION" "Downloading $VERSION")"

# Image du panel en place : elle contient le vérificateur de signature de la version installée
PANEL_IMG="$($CTR inspect --format '{{.Image}}' ace-panel 2>/dev/null || true)"
verify_signed() {
    [ -n "$PANEL_IMG" ] || return 2
    $CTR run --rm --entrypoint python -v "$TMP:/verify:ro" "$PANEL_IMG" \
        /panel/release/verify_release.py /verify/latest-stable.json /verify/latest-stable.json.sig \
        /verify/panel.zip "$TAG" >/dev/null 2>"$TMP/verify.err"
}
# Le panel installé sait vérifier une signature (v2.3.0 et suivantes) : elle devient obligatoire,
# même pour une mise à jour lancée à la main (sinon une release sans .sig passerait sur la seule
# empreinte SHA256SUMS, publiée au même endroit que l'archive).
has_verifier() {
    [ -n "$PANEL_IMG" ] && $CTR run --rm --entrypoint test "$PANEL_IMG" -f /panel/release/verify_release.py >/dev/null 2>&1
}

if [ -n "$SOURCE" ]; then
    [ -f "$SOURCE" ] || die "$(t "Archive introuvable : $SOURCE" "Archive not found: $SOURCE")"
    cp "$SOURCE" "$TMP/panel.zip"
    TAG="local"
    ok "$(t "Archive locale : $SOURCE" "Local archive: $SOURCE")"
else
    # ACE_PANEL_RELEASE_BASE (.env) : autre dossier de releases, pour tester une mise à jour avant
    # publication (la signature reste exigée avec la clé du panel installé)
    RELEASE_BASE="$(grep -m1 '^ACE_PANEL_RELEASE_BASE=' "$DIR/.env" 2>/dev/null | cut -d= -f2- | tr -d '\r' || true)"
    if [ -n "$RELEASE_BASE" ] && [ -n "$VERSION" ]; then
        TAG="$VERSION"
        BASE="${RELEASE_BASE%/}"
    else
        API="https://api.github.com/repos/$REPO/releases/${VERSION:+tags/$VERSION}"
        [ -n "$VERSION" ] || API="${API}latest"
        RELEASE="$(curl -fsSL "$API")" || die "$(t "Release introuvable sur GitHub ($API)" "Release not found on GitHub ($API)")"
        TAG="$(printf '%s' "$RELEASE" | grep -m1 '"tag_name"' | sed -E 's/.*"tag_name": *"([^"]+)".*/\1/')"
        [ -n "$TAG" ] || die "$(t "Version de la release illisible" "Unreadable release version")"
        BASE="https://github.com/$REPO/releases/download/$TAG"
    fi
    printf '%s' "$TAG" | grep -qE '^v[0-9]+\.[0-9]+\.[0-9]+([.-][A-Za-z0-9]+)*$' || die "$(t "Nom de version inattendu : $TAG" "Unexpected version name: $TAG")"
    VERSION="$TAG"
    say "$(t "Téléchargement du panel $TAG" "Downloading panel $TAG")"
    curl -fsSL -o "$TMP/panel.zip" "$BASE/pannel-ac-evo-docker-$TAG.zip" || die "$(t "Téléchargement impossible" "Download failed")"

    status verify "$(t "Vérification de la signature" "Checking the signature")"
    signed=0
    if curl -fsSL -o "$TMP/latest-stable.json" "$BASE/latest-stable.json" 2>/dev/null \
       && curl -fsSL -o "$TMP/latest-stable.json.sig" "$BASE/latest-stable.json.sig" 2>/dev/null; then
        if verify_signed; then
            signed=1
            ok "$(t "Signature et empreinte vérifiées" "Signature and checksum verified")"
        elif [ -n "$PANEL_IMG" ] && [ -s "$TMP/verify.err" ] && ! grep -q "No such file" "$TMP/verify.err"; then
            raison="$(sed 's/^refusé : //' "$TMP/verify.err")"
            die "$(t "Release refusée : $raison" "Release refused: $raison")"
        fi
    fi
    if [ "$signed" -eq 0 ]; then
        # Première installation (aucun code de confiance en place) ou release sans manifeste signé
        [ "$FROM_PANEL" -eq 0 ] || die "$(t "Release $TAG sans signature vérifiable : mise à jour refusée" "Release $TAG has no verifiable signature: update refused")"
        ! has_verifier || die "$(t "Release $TAG sans signature vérifiable alors que le panel installé sait la vérifier : mise à jour refusée" "Release $TAG has no verifiable signature, although the installed panel can check one: update refused")"
        if curl -fsSL -o "$TMP/SHA256SUMS" "$BASE/SHA256SUMS" 2>/dev/null; then
            expected="$(grep " pannel-ac-evo-docker-$TAG.zip\$" "$TMP/SHA256SUMS" | cut -d' ' -f1 || true)"
            actual="$(sha256sum "$TMP/panel.zip" | cut -d' ' -f1)"
            [ -n "$expected" ] && [ "$expected" = "$actual" ] || die "$(t "Empreinte SHA-256 incorrecte : archive refusée" "Wrong SHA-256 checksum: archive refused")"
            ok "$(t "Empreinte SHA-256 vérifiée" "SHA-256 checksum verified")"
        else
            warn "$(t "Pas de fichier SHA256SUMS pour $TAG (release ancienne) : empreinte non vérifiée" "No SHA256SUMS file for $TAG (old release): checksum not verified")"
        fi
    fi
fi

mkdir -p "$TMP/src"
unzip -q "$TMP/panel.zip" -d "$TMP/src"
[ -f "$TMP/src/docker-compose.yml" ] || die "$(t "Archive inattendue (pas de docker-compose.yml)" "Unexpected archive (no docker-compose.yml)")"

FIRST_INSTALL=1
[ -f "$DIR/.env" ] && FIRST_INSTALL=0
[ -d "$DIR/.git" ] && warn "$(t "Installation faite avec git détectée : les fichiers sont remplacés par ceux de la release (vos réglages restent)." "Git-based installation detected: files are replaced with those of the release (your settings stay).")"

# ── 3. Sauvegarde pour le retour arrière (mise à jour seulement) ─────────────
# Code (hors données de l'utilisateur) et images en place : restaurés si la nouvelle version ne se
# construit pas ou si le panel ne répond plus. Rangés hors du dossier update/ partagé avec le panel.
ROLLBACK=0
if [ "$FIRST_INSTALL" -eq 0 ] && [ -n "$PANEL_IMG" ]; then
    mkdir -p "$DIR/.rollback"
    tar -C "$DIR" --exclude=./aceserver --exclude=./media --exclude=./update --exclude=./.rollback \
        --exclude=./.env --exclude=./logs --exclude=./data --exclude=./.git --exclude=./update.log \
        --exclude=./docker-compose.override.yml \
        -czf "$DIR/.rollback/code.tgz" .
    PANEL_NAME="$($CTR inspect --format '{{.Config.Image}}' ace-panel)"
    SERVER_IMG="$($CTR inspect --format '{{.Image}}' ace-server 2>/dev/null || true)"
    SERVER_NAME="$($CTR inspect --format '{{.Config.Image}}' ace-server 2>/dev/null || true)"
    # Un tag garde les images en place : sans lui, une image qui perd son nom à la construction
    # est effacée dès qu'aucun container ne l'utilise (stockage containerd de Docker)
    # (par le nom : avant la construction il désigne l'image en service ; l'identifiant renvoyé
    # par « $CTR inspect » d'un container n'est pas accepté par « $CTR tag » avec containerd)
    $CTR tag "$PANEL_NAME" ace-evo-panel-rollback:panel
    [ -z "$SERVER_IMG" ] || $CTR tag "$SERVER_NAME" ace-evo-panel-rollback:server
    ROLLBACK=1
fi

mkdir -p "$DIR"
# Les données de l'utilisateur ne sont pas dans l'archive (.env, base, configurations, fichiers du jeu) :
# la copier par-dessus remplace le code et garde tout le reste.
cp -a "$TMP/src/." "$DIR/"
cd "$DIR"
ok "$(t "Panel $TAG copié dans $DIR" "Panel $TAG copied to $DIR")"

# ── 4. Réglages (première installation seulement) ────────────────────────────
mkdir -p aceserver/configs media update
# Ce fichier doit exister avant le démarrage (sinon Docker crée un dossier à sa place)
[ -d docker-compose.override.yml ] && rmdir docker-compose.override.yml 2>/dev/null || true
[ -e docker-compose.override.yml ] || : > docker-compose.override.yml
# Override écrit par une version antérieure à 2.3.0 : volumes Wine des serveurs additionnels déclarés
# « external » sans leur vrai nom, compose refusait alors tout le projet. Le nouveau panel le régénère
# correctement, mais seulement une fois démarré : on le répare ici, une fois, à partir du volume Wine
# du serveur principal (ex. pannel-ac-evo-server_wine_prefix → …_wine_prefix_2).
if grep -q '^    external: true$' docker-compose.override.yml && ! grep -q '^    name: ' docker-compose.override.yml; then
    REF_VOL="$($CTR inspect ace-server --format '{{range .Mounts}}{{if eq .Destination "/root/.wine"}}{{.Name}}{{end}}{{end}}' 2>/dev/null || true)"
    if [ -n "$REF_VOL" ]; then
        awk -v ref="$REF_VOL" '
            /^  wine_prefix_[0-9]+:$/ { n = $1; sub(/^wine_prefix_/, "", n); sub(/:$/, "", n); print; next }
            /^    external: true$/ && n != "" { print; print "    name: " ref "_" n; n = ""; next }
            { print }' docker-compose.override.yml > docker-compose.override.yml.new
        cat docker-compose.override.yml.new > docker-compose.override.yml   # même fichier (monté dans le panel)
        rm -f docker-compose.override.yml.new
        ok "$(t "Fichier override réparé (noms des volumes des serveurs additionnels)" "Override file repaired (volume names of the additional servers)")"
    fi
fi

PANEL_PORT="${OPT_PORT:-$(grep -m1 '^PANEL_PORT=' .env 2>/dev/null | cut -d= -f2 || true)}"   # pas de .env à la 1re installation
PANEL_PORT="${PANEL_PORT:-4300}"
IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
IP="${IP:-localhost}"

if [ "$FIRST_INSTALL" -eq 1 ]; then
    rand() { head -c 64 /dev/urandom | od -An -tx1 | tr -d ' \n' | cut -c1-"$1"; }
    # Aucun secret ici : la clé de session et le mot de passe du premier accès sont générés par le
    # panel à son premier démarrage (config.py et app/__init__.py), hors de tout fichier de réglages.
    # Ce fichier ne porte que les valeurs de départ des réglages, modifiables ensuite dans Paramètres,
    # et le port, seule valeur que Docker Compose lit lui-même (publication du port).
    sed -e "s|^SECRET_KEY=.*|# SECRET_KEY : généré par le panel dans data/secret.key|" \
        -e "s|^ADMIN_PASSWORD=.*|# ADMIN_PASSWORD : aucun compte admin par défaut|" \
        -e "s|^SUPERADMIN_PASSWORD=.*|# SUPERADMIN_PASSWORD : généré, cf. data/premier-acces.txt|" \
        -e "s|^RESULTS_INGEST_SECRET=.*|RESULTS_INGEST_SECRET=$(rand 32)|" \
        -e "s|^PANEL_PORT=.*|PANEL_PORT=$PANEL_PORT|" \
        -e "s|^PANEL_URL=.*|PANEL_URL=${OPT_URL:-http://$IP:$PANEL_PORT}|" \
        -e "s|^SESSION_COOKIE_SECURE=.*|SESSION_COOKIE_SECURE=false|" \
        .env.example > .env
    chmod 600 .env
    # Témoin retiré une fois les identifiants affichés : si cette installation s'arrête avant la fin,
    # la suivante trouve le .env mais affiche quand même les identifiants
    : > .credentials-pending
    ok "$(t "Réglages de départ créés (.env) — aucun secret dedans" "Starting settings created (.env) — no secret in it")"
else
    ok "$(t "Réglages existants conservés (.env)" "Existing settings kept (.env)")"
fi

# Podman : socket de son API à la place de celui de Docker (absent d'une machine sans Docker), et
# politique de relance que podman-restart.service sait reprendre. Lus par docker-compose.yml.
if [ "$ENGINE" = podman ]; then
    grep -q '^CONTAINER_SOCK=' .env    || printf '\n# Podman (install.sh)\nCONTAINER_SOCK=/run/podman/podman.sock\n' >> .env
    grep -q '^CONTAINER_RESTART=' .env || printf 'CONTAINER_RESTART=always\n' >> .env
fi

# Mots de passe imposés en paramètre : transmis au conteneur par l'environnement de $COMPOSE
# (docker-compose.yml, service panel), donc sans jamais être écrits dans un fichier. Ils ne servent
# qu'au 1er démarrage : ensuite les comptes sont en base et ces variables sont ignorées.
[ -z "$OPT_SUPERADMIN_PW" ] || export SUPERADMIN_PASSWORD="$OPT_SUPERADMIN_PW"
[ -z "$OPT_ADMIN_PW" ]      || export ADMIN_PASSWORD="$OPT_ADMIN_PW"

# ── 5. Construction et démarrage ─────────────────────────────────────────────
# Serveurs de jeu en marche avant la mise à jour : seuls eux sont relancés ensuite (un serveur
# arrêté ne doit pas se retrouver démarré, et inscrit dans la liste publique, par une mise à jour)
RUNNING_BEFORE="$($COMPOSE ps --services --status running 2>/dev/null || true)"
START="panel dockerproxy"
for service in $RUNNING_BEFORE; do
    case "$service" in panel|dockerproxy|server_*) ;; *) START="$START $service" ;; esac
done

# Serveurs additionnels créés par le panel (API Docker) plutôt que par compose : compose ne les
# reconnaît pas comme les siens (étiquettes incomplètes, sans « config-hash ») et refuse de créer
# server_N sous le même nom. Ils sont retirés puis recréés par compose avec le même volume Wine et le
# même dossier de jeu (rien n'est perdu) ; ceux qui tournaient sont relancés.
while read -r svc name; do
    [ -n "$name" ] || continue
    $CTR inspect "$name" >/dev/null 2>&1 || continue
    hash="$($CTR inspect --format '{{index .Config.Labels "com.docker.compose.config-hash"}}' "$name" 2>/dev/null || true)"
    label="$($CTR inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' "$name" 2>/dev/null || true)"
    [ "$($CTR inspect --format '{{.State.Running}}' "$name" 2>/dev/null || true)" = true ] && START="$START $svc"
    if [ -z "$hash" ] || [ "$label" != "$svc" ]; then
        $CTR rm -f "$name" >/dev/null
        ok "$(t "Serveur additionnel $name repris par $COMPOSE" "Additional server $name taken over by $COMPOSE")"
    fi
done < <(awk '/^  server_[0-9]+:$/ { s = $1; sub(/:$/, "", s) }
              /^    container_name: / && s != "" { print s, $2; s = "" }' docker-compose.override.yml)

panel_up() {
    local deadline=$(( $(date +%s) + 300 ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        curl -fsS -m 5 -o /dev/null "http://localhost:$PANEL_PORT/login" 2>/dev/null && return 0
        sleep 5
    done
    return 1
}

rollback() {
    set +e    # aller au bout du retour arrière même si une étape échoue
    warn "$(t "$1 : retour à la version précédente" "$1: back to the previous version")"
    status rollback "$1"
    tar -C "$DIR" -xzf "$DIR/.rollback/code.tgz"
    $CTR tag ace-evo-panel-rollback:panel "$PANEL_NAME"
    [ -z "$SERVER_IMG" ] || $CTR tag ace-evo-panel-rollback:server "$SERVER_NAME"
    # --force-recreate : seul le contenu de l'image a changé, compose garderait le container cassé
    # shellcheck disable=SC2086
    $COMPOSE up -d --no-build --force-recreate $START
    panel_up
    status rolled_back "$1"
    printf '\033[1;31m ✗\033[0m %s\n' "$(t "Mise à jour annulée ($1) : version précédente rétablie" "Update cancelled ($1): previous version restored")" >&2
    exit 1
}

# Mode Portainer : tout est en place (code, override, réglages), rien n'est construit ni démarré.
# C'est Portainer qui lance la pile, sinon deux outils se disputeraient les mêmes conteneurs.
if [ "$PORTAINER_ONLY" -eq 1 ]; then
    ok "$(t "Fichiers prêts dans $DIR (version $TAG)" "Files ready in $DIR (version $TAG)")"
    if [ "$LANGUE" = fr ]; then
        printf '\nÀ faire dans Portainer :\n'
        printf '  1. Stacks → Add stack → Repository ou Upload\n'
        printf '  2. Fichier : %s/docker-compose.yml (avec %s/docker-compose.override.yml s'\''il existe)\n' "$DIR" "$DIR"
        printf '  3. Variable d'\''environnement GIT_HASH = %s\n' "$TAG"
        printf '  4. Déployer, puis ouvrir le panel sur le port %s\n\n' "${OPT_PORT:-4300}"
        printf 'Le mot de passe du premier accès est écrit par le panel à son premier démarrage,\n'
        printf 'dans %s/data/premier-acces.txt.\n' "$DIR"
        printf 'Aucun agent de mise à jour n'\''a été posé : relancez ce script avec --portainer pour\n'
        printf 'préparer une nouvelle version, puis redéployez la pile depuis Portainer.\n'
    else
        printf '\nTo do in Portainer:\n'
        printf '  1. Stacks → Add stack → Repository or Upload\n'
        printf '  2. File: %s/docker-compose.yml (with %s/docker-compose.override.yml if it exists)\n' "$DIR" "$DIR"
        printf '  3. Environment variable GIT_HASH = %s\n' "$TAG"
        printf '  4. Deploy, then open the panel on port %s\n\n' "${OPT_PORT:-4300}"
        printf 'The first-access password is written by the panel on its first start,\n'
        printf 'in %s/data/premier-acces.txt.\n' "$DIR"
        printf 'No update agent was installed: run this script again with --portainer to\n'
        printf 'prepare a new version, then redeploy the stack from Portainer.\n'
    fi
    status done "$(t "Fichiers prêts pour Portainer ($TAG)" "Files ready for Portainer ($TAG)")"
    exit 0
fi

status build "$(t "Construction de $TAG" "Building $TAG")"
say "$(t "Construction et démarrage (premier lancement : environ 10 minutes)" "Building and starting (first run: about 10 minutes)")"
if ! GIT_HASH="$TAG" $COMPOSE up --build --no-start --remove-orphans; then
    [ "$ROLLBACK" -eq 1 ] && rollback "$(t "construction impossible" "build failed")"
    die "$(t "La construction a échoué (voir ci-dessus)" "The build failed (see above)")"
fi
status restart "$(t "Redémarrage du panel" "Restarting the panel")"
# shellcheck disable=SC2086
$COMPOSE up -d $START

say "$(t "Attente du panel" "Waiting for the panel")"
if ! panel_up; then
    [ "$ROLLBACK" -eq 1 ] && rollback "$(t "le panel ne répond pas après la mise à jour" "the panel does not answer after the update")"
    die "$(t "Le panel ne répond pas : $COMPOSE -f $DIR/docker-compose.yml logs panel" "The panel does not answer: $COMPOSE -f $DIR/docker-compose.yml logs panel")"
fi

# ── 6. Agent de mise à jour : le bouton du panel relance ce script ───────────
if command -v systemctl >/dev/null && [ -d /run/systemd/system ] && [[ "$DIR" != *[[:space:]]* ]]; then
    cat > "/etc/systemd/system/$UNIT.service" <<EOF
[Unit]
Description=Mise à jour du panel AC EVO demandée depuis le panel

[Service]
Type=oneshot
ExecStart=/bin/bash $DIR/install.sh --dir $DIR --from-panel
TimeoutStartSec=3600
EOF
    cat > "/etc/systemd/system/$UNIT.path" <<EOF
[Unit]
Description=Surveille les demandes de mise à jour du panel AC EVO

[Path]
PathExists=$DIR/update/request.json
Unit=$UNIT.service

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --now "$UNIT.path" >/dev/null 2>&1
    printf '{"agent": "systemd", "installed_at": %s}\n' "$(date +%s)" > update/agent.json
    ok "$(t "Mise à jour depuis le panel activée (service $UNIT)" "Updates from the panel enabled (service $UNIT)")"
else
    warn "$(t "systemd absent : la mise à jour depuis le panel n'est pas disponible (relancez ce script pour mettre à jour)" "No systemd: updating from the panel is not available (run this script again to update)")"
fi

rm -rf "$DIR/.rollback"
$CTR rmi ace-evo-panel-rollback:panel ace-evo-panel-rollback:server >/dev/null 2>&1 || true
status "done" "$(t "Panel $TAG en ligne" "Panel $TAG online")"
echo
ok "$(t "Panel AC EVO $TAG en ligne : http://$IP:$PANEL_PORT" "AC EVO panel $TAG online: http://$IP:$PANEL_PORT")"
if [ "$FROM_PANEL" -eq 0 ] && [ -f "$DIR/.credentials-pending" ]; then
    # Mot de passe généré par le panel à son 1er démarrage : il l'a déposé dans data/premier-acces.txt
    # (supprimé dès qu'il est changé). Avec --superadmin-password, rien à afficher : il est connu.
    # data/ est un volume Docker : le fichier se lit dans le conteneur, pas sur la machine.
    FICHIER_ACCES="$($COMPOSE exec -T panel cat /panel/data/premier-acces.txt 2>/dev/null || true)"
    PREMIER_ACCES="$(printf '%s\n' "$FICHIER_ACCES" | sed -n 's/^ *mot de passe[^:]*: *//p' | head -1)"
    PREMIER_USER="$(printf '%s\n' "$FICHIER_ACCES" | sed -n 's/^ *utilisateur[^:]*: *//p' | head -1)"
    [ -n "$PREMIER_USER" ] || PREMIER_USER="$(grep -m1 '^SUPERADMIN_USERNAME=' .env | cut -d= -f2)"
    if [ "$LANGUE" = fr ]; then cat <<EOF

   Identifiants (à changer dans le panel) :
     superadmin : ${PREMIER_USER:-superadmin} / ${PREMIER_ACCES:-<celui que vous avez fourni>}

   Étape suivante : connectez-vous en superadmin, le panel propose de télécharger le serveur
   ACE EVO (il suffit de votre compte Steam). Ports à ouvrir vers cette machine pour les
   joueurs : 9700 TCP+UDP et 8081 TCP.
EOF
    else cat <<EOF

   Credentials (change them in the panel):
     superadmin: ${PREMIER_USER:-superadmin} / ${PREMIER_ACCES:-<the one you provided>}

   Next step: log in as superadmin, the panel offers to download the ACE EVO server
   (your Steam account is all you need). Ports to open to this machine for players:
   9700 TCP+UDP and 8081 TCP.
EOF
    fi
    rm -f "$DIR/.credentials-pending"
fi
