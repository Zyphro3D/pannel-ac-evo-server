🇬🇧 [English version](README.md)

<p align="center">
  <img src="docs/banner.png" alt="AC EVO Server Panel" width="600">
</p>

<h1 align="center">AC EVO Server Panel</h1>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-PolyForm%20Noncommercial%201.0.0-lightgrey" alt="Licence"></a>
  <img src="https://img.shields.io/github/v/release/Zyphro3D/pannel-ac-evo-server" alt="Dernière release">
  <img src="https://img.shields.io/github/last-commit/Zyphro3D/pannel-ac-evo-server" alt="Dernier commit">
  <img src="https://img.shields.io/github/issues/Zyphro3D/pannel-ac-evo-server" alt="Issues ouvertes">
  <img src="https://img.shields.io/github/stars/Zyphro3D/pannel-ac-evo-server" alt="Stars">
</p>

<p align="center">
  Interface web pour gérer un ou plusieurs serveurs dédiés Assetto Corsa EVO.<br>
  <strong>Déploiement Docker (Linux) — panel et serveur dans des containers séparés.</strong>
</p>

<p align="center">
  <a href="https://evopanel.zyphro.fr">🌐 Site evopanel.zyphro.fr</a> •
  <a href="https://github.com/Zyphro3D/pannel-ac-evo-server/wiki/Getting-Started">📖 Getting started (EN)</a> •
  <a href="https://youtu.be/gVG6A2pLf04">🎬 Tuto vidéo (FR)</a> •
  <a href="https://youtu.be/8FkRYu5EXPA">🎬 Video tutorial (EN)</a> •
  <a href="#-installation">🚀 Installation</a> •
  <a href="#configuration">Configuration</a> •
  <a href="#mise-à-jour">Mise à jour</a> •
  <a href="#changelog">Changelog</a> •
  <a href="CONTRIBUTING.md">Contribuer</a> •
  <a href="https://ko-fi.com/zyphro3d">Soutenir sur Ko-fi</a>
</p>

---

<p align="center">
  <strong>Le code source est public : utilisez-le et modifiez-le librement.</strong><br>
  Si le panel tourne sur votre serveur et vous fait gagner du temps, vous pouvez soutenir Zyphro sur Ko-fi<br>
  (versions en avance, et votre mot dans les prochaines fonctionnalités).
</p>

<p align="center">
  <a href="https://ko-fi.com/zyphro3d"><strong>Soutenir Zyphro sur Ko-fi</strong></a>
</p>

---

## Aperçu

<table>
  <tr>
    <td><img src="docs/screenshots/home.png" alt="Page d'accueil" title="Page d'accueil publique"></td>
    <td><img src="docs/screenshots/results-light.png" alt="Détail d'un résultat, thème clair" title="Le même panel en thème clair"></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/results-overview.png" alt="Résultats" title="Résultats de session"></td>
    <td><img src="docs/screenshots/results.png" alt="Détail résultats" title="Détail d'un résultat"></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/leaderboard.png" alt="Classement global" title="Classement global de la saison"></td>
    <td><img src="docs/screenshots/server-status.png" alt="Statut serveur" title="Onglet statut du serveur"></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/config.png" alt="Configuration" title="Éditeur de configuration serveur"></td>
    <td><img src="docs/screenshots/scheduling.png" alt="Programmation" title="Programmation des sessions"></td>
  </tr>
  <tr>
    <td colspan="2"><img src="docs/screenshots/server-create.png" alt="Création de serveur" title="Création d'un serveur additionnel"></td>
  </tr>
  <tr>
    <td colspan="2"><img src="docs/screenshots/collision-map.png" alt="Carte des accrochages" title="Carte des accrochages : le plan du circuit et la voiture en 3D"></td>
  </tr>
</table>

---

## Fonctionnalités

Organisées par niveau d'accès — chaque rôle hérite des fonctionnalités des rôles en dessous :
Public ⊂ Pilote ⊂ Admin ⊂ Superadmin.

<details>
<summary><strong>Voir la matrice complète des droits</strong> (cliquer pour déplier)</summary>

| Fonctionnalité | Public | Pilote | Admin | Superadmin |
|---|:---:|:---:|:---:|:---:|
| Accueil, résultats, classements, timing en direct | ✓ | ✓ | ✓ | ✓ |
| Fair-play, ELO, championnats, carte des accrochages, exports CSV des classements | ✓ | ✓ | ✓ | ✓ |
| Inscription pilote, mot de passe oublié | ✓ | ✓ | ✓ | ✓ |
| Tableau de bord, inscription/désinscription aux événements | — | ✓ | ✓ | ✓ |
| Historique personnel des tours, liaison Steam | — | ✓ | ✓ | ✓ |
| Consulter / télécharger un mod véhicule | — | ✓ | ✓ | ✓ |
| Démarrer / arrêter / redémarrer le serveur, logs, métriques | — | — | ✓ | ✓ |
| Éditeur de config (circuit, météo, sessions, voitures), roulement | — | — | ✓ | ✓ |
| Créer / publier un événement, gérer les inscriptions | — | — | ✓ | ✓ |
| Approuver / rejeter un compte pilote | — | — | ✓ | ✓ |
| Uploader / supprimer un mod, poser ses tags (catégorie, PI) | — | — | ✓ | ✓ |
| Uploader une image véhicule / circuit | — | — | ✓ | ✓ |
| Modération in-game : chat, kick, mute, pénalités, lest | — | — | ✓ | ✓ |
| Gérer les championnats, l'accès au serveur (bannissements, lest), voir la santé du serveur | — | — | ✓ | ✓ |
| Journal d'audit, sauvegarde / restauration, réglages d'accès et de sécurité | — | — | — | ✓ |
| Variables `.env`, mise à jour SteamCMD du serveur de jeu | — | — | — | ✓ |
| Créer / supprimer un serveur additionnel (multi-serveurs) | — | — | — | ✓ |
| Créer / supprimer un compte admin, changer un rôle | — | — | — | ✓ |

</details>

**🌍 Public — aucun compte requis**
- Page d'accueil : serveurs en direct (joueurs connectés, circuit en cours), calendrier des prochains événements, derniers résultats
- Timing en direct par serveur, tours invalides signalés en temps réel (track limits, split manqué)
- Chat in-game en direct sur la page timing (messages des joueurs, historique conservé 30 jours, réponses du serveur aux commandes admin visibles par les admins)
- Réactions emoji vers le chat in-game depuis la page timing (envoyées avec un symbole que le jeu sait afficher)
- Résultats de session détaillés : drapeaux, meilleurs tours, secteurs color-codés, gap au leader
- Classement par circuit avec filtres (véhicule, catégorie, plage de performance/PI) et meilleur temps mis en avant
- **Session en cours** sur le timing : nom de la session, phase (attente de départ, en cours, dernier tour, terminée) et temps restant estimé
- **Incidents et sanctions** dans chaque résultat : contacts, murs, objets, chocs avec dégâts, sanctions de course (avec leur cause, le tour et le moment)
- **Fair-play** : classement des pilotes à la conduite la plus propre (incidents par tour), avec un compteur que l'administrateur peut remettre à zéro
- **ELO** : niveau des pilotes d'après leurs courses, dans l'esprit de Low Fuel Motorsport (informatif ; refus de participation sous un seuil possible, désactivé par défaut)
- **Championnats** : points cumulés sur plusieurs courses (barème libre, bonus pole / meilleur tour, pires manches retirées, participation minimale), publics ou privés
- **Carte des accrochages** : le plan du circuit et une voiture en 3D, reliés — chaque impact (mur, voiture, objet) s'affiche à l'endroit de la piste et de la voiture où il a eu lieu, avec sa vitesse, ses dégâts et les pilotes concernés ; filtres, vue densité (37 circuits calés)
- **Contacts en direct** sur le timing (option) : qui vient de toucher qui, un mur ou un objet
- **Direction de course** (admins, avec « Contacts en direct ») : tous les contacts de la session avec l'heure et le tour, bilan par pilote, pilotes « à surveiller » à partir de 3 contacts ; résumé optionnel sur Discord, un message par minute
- Exports CSV : classement d'une session, fair-play, championnats
- Inscription pilote (validation manuelle ensuite par un admin), confirmation d'email optionnelle
- Interface multilingue : FR / EN / ES / DE / IT

**🏎️ Pilote — compte connecté**
- Tableau de bord : inscriptions à venir/passées, événements privés disponibles, désinscription tant que l'inscription est en attente
- **Historique personnel des tours** : chaque tour roulé est enregistré en direct (temps, voiture, circuit), sans attendre la fin d'une session — au-delà d'une rétention configurable, l'historique est condensé en résumés mensuels plutôt que supprimé
- Liaison de compte Steam (identité vérifiée, requise pour l'historique des tours)
- Consultation de la bibliothèque de mods véhicules (upload réservé aux admins)
- **Page publique « Mods »** : pour chaque serveur à mods, le pack et les fichiers à installer (ou le lien vers la page de l'auteur), sans compte
- **Rejoindre un championnat en une minute** : connexion Steam, pseudo, email et voiture, inscription confirmée aux manches à venir du serveur

**🛠️ Admin**
- Démarrage / arrêt / restart du serveur, watchdog auto-restart, logs et métriques CPU/RAM en direct
- Éditeur de config JSON complet : circuit, météo, sessions (Practice / Qualifying / Warmup / Race), voitures
- Banque de véhicules (97 voitures, catégories Road/Race/Track, filtres, images) et banque de circuits (36 circuits, layout, longueur, images), upload des images véhicules/circuits
- **Gestion des mods véhicules** : upload multiple par glisser-déposer (`.kspkg`), tags manuels (catégorie, PI), image de couverture auto-détectée ou personnalisée, détection et signalement des conflits d'identifiant entre mods
- **Mods par serveur** : chaque mod n'est chargé (et donc exigé des joueurs) que par les serveurs cochés ; pack client ou lien vers l'auteur par serveur
- **Serveur réservé aux inscrits** : le bot prévient en anglais un pilote non inscrit puis l'expulse après un délai, accueille un inscrit et renvoie au stand celui qui n'a pas la voiture de son inscription ; un admin du panel n'est jamais expulsé
- Roulement de configs avec file d'attente propre à chaque serveur, glisser-déposer, option cycle
- Menu Admin en 4 groupes expliqués, recherche « Où régler… ? » (`Ctrl+K`) qui mène directement au bon réglage
- Gestion complète des événements (création, publication, inscriptions, génération de l'`entry_list.json`) et des comptes pilotes (approbation/rejet)
- Emails transactionnels (approbation, rejet, rappel)
- Modération in-game depuis le panel : chat admin, kick, envoi aux stands, mute, pénalités, lest/restricteur, saut de session, **bannissement en direct** (`\ban`, enregistré dans la page Accès et signalé sur Discord)
- **Modes de jeu supplémentaires** : course instantanée, tour lancé, rallye, A vers B, test drive
- **Options de course** : course au nombre de tours, arrêt aux stands obligatoire (pneus / ravitaillement), sanctions personnalisées — toutes désactivées par défaut
- **Page Accès** : liste blanche des pilotes approuvés, bannissement par SteamID, lest et restricteur par joueur, refus selon le niveau ELO (option)
- **Avertissement de capacité** : si le nombre de joueurs dépasse celui des stands du circuit choisi
- **Vue d'ensemble** : tous les serveurs de jeu sur une page, avec le total des joueurs, le circuit, l'état, les erreurs et les boutons démarrer / redémarrer / arrêter
- **Santé du serveur** : en marche ou non, joueurs, CPU, mémoire, redémarrages, disponibilité sur 24 h et courbes, espace disque, dernière sauvegarde
- **Championnats** : création, choix des manches parmi les courses jouées, barème et bonus
- Exports CSV : tous les résultats, pilotes
- Élévation du bot du panel en admin in-game à la demande, redémarrage du container du serveur de jeu

**👑 Superadmin**
- Toutes les variables `.env` éditables depuis l'interface, sans accès SSH
- Gestion des comptes admin/superadmin (création, désactivation, suppression)
- Multi-serveurs : création, activation/désactivation, suppression de serveurs — chacun dans son propre container Docker, avec son propre bot et son propre watchdog
- **Mise à jour du serveur de jeu ACE EVO depuis l'interface** (SteamCMD, identifiants + code Steam Guard, suivi de progression en direct) — distincte de la mise à jour du panel lui-même
- **Journal d'audit** : qui a fait quoi, quand et depuis quelle adresse (connexions, serveur, réglages, comptes, sauvegardes) — jamais de secret ; filtres, export CSV, conservation configurable
- **Sauvegarde et restauration en un clic** : base, réglages, configurations, images ; sauvegarde automatique quotidienne ; restauration vérifiée (contenu, intégrité de la base, version) avec sauvegarde de sécurité préalable
- **Double authentification** : réinitialisation du 2FA d'un compte (appareil perdu)
- Upload des images véhicules/circuits

**🔒 Sécurité**
- **Panel sans root** : dans son conteneur, le panel tourne sous un compte sans droits (uid 1000) ; les installations existantes sont converties au premier démarrage
- CSRF, rate limiting, protection anti brute-force sur le login (blocage IP après 5 échecs), HSTS, CSP, X-Frame-Options
- **Double authentification (TOTP)** pour les comptes administrateurs : Google Authenticator, Aegis, 2FAS, Bitwarden… avec QR code, 10 codes de secours à usage unique, codes non rejouables
- **Journal d'audit** de toutes les actions d'administration
- **Ingestion des résultats authentifiée** : le serveur de jeu s'identifie par un jeton propre à l'installation, avec ou sans reverse proxy ; toute requête sans ce jeton est refusée
- **IP réelle des visiteurs** derrière un reverse proxy (`TRUSTED_PROXIES`) : limite de débit et anti-brute-force par visiteur, pas par proxy
- Dépendances à jour (contrôle `pip-audit`), restauration de sauvegarde protégée contre les archives piégées

**🔔 Notifications Discord**
- Webhooks configurables par serveur : démarrage/arrêt/crash, connexions joueurs, meilleur tour, actions admin — avec fallback sur le webhook global
- Messages lisibles : serveur en en-tête, heure affichée dans le fuseau de chaque lecteur, noms de voitures et de circuits en clair, pseudo cliquable vers Steam, record du serveur rappelé avec le meilleur tour, message de plantage qui passe au vert quand le serveur repart
- **Récapitulatif de fin de session** (option) : podium, meilleur tour, incidents et sanctions regroupés par pilote ; notification des bannissements

**🎨 Interface**
- **Thème clair et thème foncé** (bouton soleil/lune ; suit le réglage de l'appareil par défaut), lisible sur téléphone
- UI Tailwind CSS v3 + HTMX + Alpine.js — actions sans rechargement, toasts temps réel, transitions fluides
- Fuseau horaire configurable, statut rafraîchi toutes les 5 s
- Footer avec version, git hash et liens GitHub

---

## 🚀 Installation

> 📖 **Pas à pas avec captures / step-by-step guide with screenshots (English):** [Getting started](https://github.com/Zyphro3D/pannel-ac-evo-server/wiki/Getting-Started)
>
> 🎬 **Tuto vidéo (8 min) :** [en français](https://youtu.be/gVG6A2pLf04) · [in English](https://youtu.be/8FkRYu5EXPA) : installation, premiers pas, serveur, mods, pilotes, événements, direct et résultats.

Une seule commande installe le panel et son serveur de jeu (Docker, Wine compris) ; **la même commande le met à jour**. Rien à cloner, rien à configurer à la main : clés et mots de passe sont générés, et le panel installe lui-même SteamCMD puis vous propose de télécharger le serveur ACE EVO dès la première connexion — il suffit de saisir votre compte Steam.

**Prérequis** : un compte Steam qui possède Assetto Corsa EVO (le compte anonyme de Steam n'a pas accès au serveur).

### 🐧 Linux (Debian, Ubuntu…)

```bash
curl -fsSL https://raw.githubusercontent.com/Zyphro3D/pannel-ac-evo-server/master/install.sh | sudo bash
```

#### Moteur de conteneurs

Un mot au lancement le désigne : `… | sudo bash -s -- --podman`.

| Mot | Ce que fait le script |
|---|---|
| `--docker` | Installe Docker s'il manque, puis construit et démarre la pile |
| `--podman` | Installe Podman s'il manque, puis construit et démarre la pile. Podman 4.7 ou plus ; Docker Compose v2 (l'outil seul, sans Docker) est installé avec. `podman-compose` n'est pas pris en charge |
| `--portainer` | **N'installe et ne démarre rien** : prépare les fichiers, puis indique la pile à déployer depuis Portainer |

Sans l'un de ces mots, le script **garde le moteur de l'installation déjà en place**, et pose la question s'il n'y en a pas.

Le panel s'installe dans `/opt/pannel-ac-evo-server` (option `--dir`).

### 🪟 Windows 10 / 11

Dans **Terminal (administrateur)** (clic droit sur Démarrer) :

```powershell
irm https://raw.githubusercontent.com/Zyphro3D/pannel-ac-evo-server/master/install.ps1 | iex
```

Docker Desktop est installé (winget) s'il manque : redémarrez alors Windows, ouvrez Docker Desktop une fois, et relancez la commande. Le script ouvre aussi les ports du panel et du jeu dans le pare-feu Windows (réseau privé). Le panel s'installe dans `%USERPROFILE%\ace-evo-panel`.

> **Docker Desktop doit rester lancé** pour que le panel et le serveur tournent : activez *Settings → General → Start Docker Desktop when you sign in to your computer*.
>
> **Podman sous Windows** (`$AcePanelEngine = 'podman'`) : Windows 11 22H2 ou plus. Après vous l'avoir demandé, le script passe WSL en réseau *mirrored* (`.wslconfig`, valable pour toutes vos distributions WSL) pour que les joueurs atteignent le serveur ; le pare-feu Windows continue de filtrer, seuls les ports du panel et du jeu sont ouverts. Sur une version plus ancienne de Windows, utilisez Docker Desktop.
>
> Docker Desktop cache l'adresse des visiteurs : le panel les voit tous avec la même, donc après plusieurs mots de passe faux la connexion est bloquée un moment pour tout le monde. Pour un panel ouvert sur Internet, passez par un reverse proxy et renseignez `TRUSTED_PROXIES`.

### Ensuite

1. À la fin, le script affiche l'adresse du panel (`http://IP:4300`) et les identifiants générés (aussi dans le fichier `.env`) : **changez les mots de passe** dans le panel.
2. Connectez-vous en **superadmin** : le panel propose de télécharger le serveur ACE EVO. Saisissez votre compte Steam (identifiant, mot de passe, code Steam Guard si demandé) — rien n'est conservé.
3. Démarrez le serveur depuis la page **Serveur**. Au premier démarrage, le runtime Visual C++ nécessaire au serveur sous Wine s'installe tout seul (une à deux minutes).

Premier lancement : environ 10 minutes (construction des images).

### Ouvrir les ports (accès depuis internet)

Configurez une redirection de ports sur votre box/routeur vers l'IP locale de votre serveur.

| Port | Protocole | Usage |
|---|---|---|
| `9700` | UDP + TCP | Connexions des joueurs (serveur de jeu ACE EVO) |
| `8081` | TCP | API HTTP ACE EVO — enregistrement Kunos (liste publique des serveurs) |
| `4300` | TCP | Interface web du panel — HTTP direct |
| `443` | TCP | Interface web du panel — HTTPS (Let's Encrypt ou reverse proxy) |

> **Multi-serveur** : chaque serveur supplémentaire utilise ses propres ports (ex. serveur 2 : 9701 TCP/UDP + 8082 HTTP). Ouvrez les ports correspondants.

### Accès HTTPS (optionnel)

**Mode 1 — HTTP direct** (défaut, aucune config supplémentaire)
```
http://IP:4300
```

**Mode 2 — HTTPS intégré via Let's Encrypt**

```bash
sudo apt install certbot
sudo certbot certonly --standalone -d votre-domaine.fr
```

Dans `.env` :
```env
PANEL_PORT=443
SSL_CERTFILE=/etc/letsencrypt/live/votre-domaine.fr/fullchain.pem
SSL_KEYFILE=/etc/letsencrypt/live/votre-domaine.fr/privkey.pem
SESSION_COOKIE_SECURE=true
```

Dans `docker-compose.yml`, décommentez la ligne :
```yaml
- /etc/letsencrypt:/etc/letsencrypt:ro
```

Après chaque renouvellement du certificat :
```bash
docker compose up -d panel
```

**Mode 3 — Reverse proxy (Nginx, Caddy…)**

Laissez le panel sur HTTP port 4300 et gérez le SSL côté reverse proxy. Assurez-vous que `SESSION_COOKIE_SECURE=true` est défini dans `.env`.

### Architecture

```
docker compose
├── ace-panel       → Flask (port 4300) — rebuild rapide sans toucher au jeu
├── ace-server      → Wine + ACE EVO exe (ports 9700, 8081) — géré par le panel
├── ace-server-*    → Serveurs additionnels (multi-serveur, ports configurables)
└── dockerproxy     → Proxy Docker socket (isolation sécurité)

Volumes persistants :
  ./aceserver      → /aceserver   (configs, résultats, binaires)
  ./media          → /panel/media (images circuits, véhicules, bannières)
  panel_data                      (base de données SQLite)
  wine_prefix                     (prefix Wine du serveur principal, runtime Visual C++ compris)
  steamcmd                        (SteamCMD, installé automatiquement par le panel)
```

**Structure du dossier `aceserver/` :**
```
aceserver/
├── AssettoCorsaEVOServer.exe   ← téléchargé par le panel (SteamCMD), non versionné
├── cars.json                   ← liste des voitures disponibles
├── events_practice.json        ← modèles de sessions practice
├── events_race_weekend.json    ← modèles de sessions race weekend
├── configs/                    ← fichiers de config JSON — créés par le panel, non versionnés
│   ├── default.json            ← créé automatiquement au premier démarrage
│   ├── *.json                  ← configs créées depuis l'interface
│   └── default.json.example   ← template fourni dans le repo
└── results/                    ← résultats de session — non versionnés
    └── result*.json
```

---

## Configuration

Le fichier `.env` est **facultatif** : le panel démarre sans, génère sa clé de session
(`data/secret.key`) et le mot de passe du premier accès (`data/premier-acces.txt`, retiré dès qu'il
est changé dans le panel), et tous les réglages se font ensuite dans **Paramètres**. Les variables
ci-dessous ne servent qu'à imposer des valeurs de départ, par fichier `.env` ou par l'environnement
du conteneur (`install.sh --superadmin-password`, `--port`, `--url`).

Mot de passe administrateur perdu : sur la machine du panel,
`docker compose exec panel python3 mot-de-passe.py superadmin` en remet un (affiché).

Référence complète (voir aussi `.env.example`) :

### Général

| Variable | Description | Défaut |
|---|---|---|
| `SECRET_KEY` | Clé secrète Flask. Vide : générée au 1er démarrage dans `data/secret.key` et conservée | générée |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | Compte admin, créé au 1er démarrage seulement. Sans mot de passe, aucun compte admin n'est créé | `admin` / — |
| `SUPERADMIN_USERNAME` / `SUPERADMIN_PASSWORD` | Compte superadmin, créé au 1er démarrage seulement. Sans mot de passe, il en est généré un, déposé dans `data/premier-acces.txt` | `superadmin` / généré |
| `PANEL_DATA_DIR` | Dossier des données du panel (secrets générés, réglages) | `data/` |
| `PANEL_URL` | URL publique (liens dans les emails, retour de connexion Steam : doit être le domaine utilisé par les visiteurs) | `http://localhost:4300` |
| `PANEL_TIMEZONE` | Fuseau horaire | `Europe/Paris` |
| `DEFAULT_LOCALE` | Langue par défaut (`fr` / `en` / `es` / `de` / `it`) | `fr` |
| `SESSION_COOKIE_SECURE` | `true` derrière HTTPS, `false` en HTTP direct | `true` |
| `PANEL_PORT` | Port d'écoute du panel | `4300` |
| `PANEL_GITHUB_URL` | URL GitHub du projet (affichée dans le footer) | dépôt officiel |
| `RESULTS_INGEST_SECRET` | Secret HMAC du webhook résultats (`/api/results/ingest`). Facultatif : le serveur de jeu s'authentifie déjà par le jeton `sig` de l'URL que le panel lui donne ; toute requête sans jeton ni signature est refusée | — |
| `TRUSTED_PROXIES` | Reverse proxys autorisés à indiquer l'IP réelle du visiteur (adresses ou réseaux CIDR, séparés par des virgules). **Derrière Caddy/nginx/Cloudflare**, indiquer l'adresse du proxy vue par le panel : sans cela, limite de débit et anti-brute-force du login sont partagés par tous les visiteurs. Panel exposé directement : laisser vide | — |
| `BACKUP_AUTO` / `BACKUP_KEEP` | Sauvegarde automatique quotidienne du panel (base, réglages, configurations, images) et nombre de sauvegardes automatiques conservées | `true` / `7` |
| `PANEL_RUN_AS_ROOT` | `1` = le panel reste en root dans son conteneur, comme avant la 2.6.0 (à réserver aux montages que le compte `panel` ne peut pas lire) | — |
| `AUDIT_RETENTION_DAYS` | Durée de conservation du journal d'audit, en jours | `365` |
| `RATING_ENFORCE` / `RATING_MIN_TO_JOIN` / `RATING_MIN_RACES` | Refus des pilotes définitifs dont l'ELO est sous le seuil (liste noire du serveur de jeu, nécessite le contrôle d'accès) ; réglé depuis la page Accès | `false` / `0` / `5` |
| `LIVE_COLLISIONS` | Affiche les derniers contacts sur le timing : lance le serveur de jeu avec `-log_debug gameplay` (une douzaine de lignes de log par session) ; pris en compte au prochain démarrage du serveur de jeu | `false` |
| `ACCESS_CONTROL_ENABLED` / `ACCESS_APPROVED_ONLY` | Contrôle d'accès au serveur de jeu (liste blanche des pilotes approuvés, bannissements, lest et restricteur) ; réglé depuis la page Accès | `false` / `false` |
| `SERVER_ENTRY_LIST_PATH` | Chemin d'un fichier d'engagés défini à la main : il reste prioritaire sur le contrôle d'accès | — |
| `LAP_HISTORY_RETENTION_MONTHS` | Nombre de mois de conservation détaillée de l'historique des tours pilote, au-delà archivé en résumé mensuel | `6` |

### Serveur de jeu

| Variable | Description | Défaut |
|---|---|---|
| `ACESERVER_HTTP_PORT` | Port HTTP de l'API ACE EVO (Kunos registration) | `8081` |
| `ACESERVER_TCP_HOST` | Hôte TCP ACE EVO | `127.0.0.1` |
| `ACESERVER_TCP_PORT` | Port TCP ACE EVO | `9700` |
| `SERVER_NAME` | Nom affiché dans la liste des serveurs ACE EVO | `ACE EVO Server` |
| `SERVER_MAX_PLAYERS` | Nombre de joueurs d'une nouvelle configuration (chacune garde ensuite le sien, réglé à côté du circuit) | `8` |

### Bot TCP in-game *(optionnel)*

Le bot TCP se connecte au serveur ACE EVO pour envoyer des messages de bienvenue, détecter les meilleurs tours et alimenter le timing en direct.

| Variable | Description | Défaut |
|---|---|---|
| `ACE_BOT_STEAM_ID` | Steam ID du compte bot — **laisser vide pour désactiver** | — |
| `ACE_BOT_CAR_MODEL` | Modèle de voiture utilisé par le bot pour la connexion | `preset_190_evo_ii` |
| `ACE_BOT_IS_ADMIN` | `true` pour envoyer automatiquement `\admin <password>` à la connexion | `false` |
| `ACE_BOT_NAME` | Nom affiché comme expéditeur des messages du bot dans le chat du jeu (le bot occupe alors une place de stand) | — (« LoadingPlayer ») |
| `ACE_BOT_WELCOME_DELAY` | Délai en secondes avant les messages d'accueil | `20` |
| `ACE_BOT_MSG_WELCOME` | Message de bienvenue (variables : `{name}`, `{discord_url}`, `{site_url}`) | — |
| `ACE_BOT_MSG_DISCORD` | Message Discord envoyé si `DISCORD_INVITE_URL` est défini | — |
| `ACE_BOT_MSG_SITE` | Message site envoyé si `PANEL_URL` est défini | — |

> **Multi-serveur** : un bot indépendant est démarré automatiquement pour chaque serveur activé. Chaque bot se connecte au container ACE EVO correspondant sur son port interne.

### HTTPS / SSL *(optionnel)*

| Variable | Description |
|---|---|
| `SSL_CERTFILE` | Chemin vers le certificat (ex: `/etc/letsencrypt/live/domain/fullchain.pem`) |
| `SSL_KEYFILE` | Chemin vers la clé privée (ex: `/etc/letsencrypt/live/domain/privkey.pem`) |

> Si les deux variables sont renseignées, le panel démarre en HTTPS via gunicorn. Sinon, il utilise waitress en HTTP.

### Discord *(optionnel)*

| Variable | Description |
|---|---|
| `DISCORD_WEBHOOK_URL` | Webhook principal (démarrage / arrêt / crash) |
| `DISCORD_PILOTS_WEBHOOK_URL` | Webhook pilotes — fallback sur le principal si vide |
| `DISCORD_RACE_WEBHOOK_URL` | Webhook course — fallback sur le principal si vide |
| `DISCORD_INVITE_URL` | Lien d'invitation affiché sur la page d'accueil |
| `DISCORD_NOTIFY_SESSION_SUMMARY` | Récapitulatif de fin de session sur le webhook course (podium, meilleur tour, incidents, sanctions) | `false` |
| `DISCORD_NOTIFY_CONTACTS` | Contacts avec dégâts sur le webhook course, regroupés en un message par minute (demande « Contacts en direct ») | `false` |

### Emails *(optionnel)*

| Variable | Description | Défaut |
|---|---|---|
| `MAIL_SERVER` | Serveur SMTP — vide pour désactiver | — |
| `MAIL_PORT` | Port SMTP | `587` |
| `MAIL_USE_TLS` | STARTTLS | `true` |
| `MAIL_TLS_VERIFY` | Vérifie le certificat du serveur mail ; `false` seulement pour un relais local auto-signé | `true` |
| `MAIL_USERNAME` / `MAIL_PASSWORD` | Identifiants SMTP | — |
| `MAIL_FROM` | Adresse expéditeur | — |
| `MAIL_ADMIN` | Adresse(s) admin pour les notifications (virgule) | — |

---

## Mise à jour

**Depuis le panel** : *Admin → Mise à jour*, bouton « Mettre à jour » (superadmin). Chaque version est signée ; la machine vérifie signature et empreinte, reconstruit, redémarre et revient à la version précédente si le panel ne répond plus. Cette fonction s'active en lançant une fois la commande d'installation ci-dessous (elle installe l'agent de mise à jour : service systemd sous Linux, tâche planifiée à l'ouverture de session sous Windows).

**À la main** : relancez la commande d'installation (Linux : `curl … install.sh | sudo bash`, Windows : `irm … install.ps1 | iex`) : elle télécharge la dernière version, vérifie son empreinte SHA-256, remplace le code et reconstruit les containers.

Le `.env`, la base de données, les configurations et les fichiers du jeu ne sont jamais modifiés par une mise à jour. Les migrations de schéma s'appliquent automatiquement au démarrage.

> **Installation faite avec `git clone`** : `git pull` puis `docker compose up -d --build` fonctionne toujours ; le script d'installation peut aussi être lancé dans le même dossier (`--dir`), vos réglages sont conservés.

> **Rebuild complet et multi-serveur** : `docker-compose.override.yml` est auto-généré par le panel et référence tous vos serveurs additionnels. Un `docker compose up -d --build` reconstruit **tous** les containers (principal + additionnels) sans intervention manuelle.

> **Personnalisations Docker locales** : ne modifiez pas `docker-compose.yml` directement — vos changements seraient écrasés à chaque mise à jour. Utilisez `docker-compose.override.yml` à la place (Docker Compose le fusionne automatiquement). Notez que le panel régénère ce fichier pour la section `services` des serveurs additionnels ; ajoutez vos surcharges dans une section séparée.

> **Configs serveur** : les fichiers `aceserver/configs/*.json` sont créés et gérés par le panel, ils ne sont pas versionnés. Une mise à jour ne les modifiera jamais.

> **Ceci met à jour le panel, pas le serveur de jeu.** Pour mettre à jour ACE EVO Server lui-même (nouveau build Steam), utilisez le bouton de mise à jour dans l'interface (superadmin) — il lance SteamCMD avec suivi de progression, sans passer par la ligne de commande.

---

## Changelog

Voir [CHANGELOG.md](CHANGELOG.md) pour l'historique complet des versions.

---

## Soutenir le projet

Le panel est développé sur le temps libre, distribué gratuitement, et maintenu activement.
Si vous l'utilisez pour vos courses ou votre club, un don libre sur Ko-fi fait plaisir — rien n'y est réservé aux donateurs.

<a href="https://ko-fi.com/zyphro3d"><strong>Soutenir Zyphro sur Ko-fi</strong></a>

---

## Licence

[PolyForm Noncommercial 1.0.0](LICENSE) — vous pouvez utiliser, copier, modifier et redistribuer le panel pour tout usage **non commercial**, en conservant les mentions de licence. Tout usage commercial est interdit. © 2026 Florian Praturlon. Les versions publiées jusqu’à la v2.3.0 restent sous CC BY-NC 4.0, et celles jusqu’à la v2.11.2 sous Elastic License 2.0, pour celles et ceux qui les ont reçues.

> **Crédits Wine** : approche Docker inspirée de [VandaLpr/acevo-docker-server](https://github.com/VandaLpr/acevo-docker-server).
