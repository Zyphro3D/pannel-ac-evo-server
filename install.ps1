# Installation et mise à jour du panel AC EVO sous Windows (Docker Desktop).
#
#   Dans « Terminal (administrateur) » :
#   irm https://raw.githubusercontent.com/Zyphro3D/pannel-ac-evo-server/master/install.ps1 | iex
#
# Relancer la même commande met le panel à jour : réglages (.env), base de données, fichiers du jeu
# et configurations sont conservés. Fait tout ce qui était manuel : Docker Desktop (installé par winget
# s'il manque), téléchargement de la dernière release (sans git, signature et empreinte vérifiées),
# fichier override, pare-feu Windows, construction et démarrage. Aucun secret n'est écrit dans un
# fichier de réglages : le panel génère sa clé de session et le mot de passe du premier accès à son
# premier démarrage (data\secret.key, data\premier-acces.txt), sauf si $AcePanelSuperadminPassword
# ou $AcePanelAdminPassword en imposent un.
# Le serveur de jeu se télécharge ensuite depuis le panel (SteamCMD est installé automatiquement).
# Installe aussi l'agent de mise à jour (tâche planifiée à l'ouverture de session) : le bouton
# « Mettre à jour » du panel relance ce script. Une mise à jour qui échoue revient à la version précédente.
#
# Variables facultatives (à définir avant la commande) :
#   $AcePanelDir     dossier d'installation (défaut : <profil>\ace-evo-panel)
#   $AcePanelVersion version à installer, ex. "v2.2.0" (défaut : la dernière release)
#   $AcePanelSource  archive .zip locale au lieu du téléchargement (tests)
#   $AcePanelPort    port d'écoute du panel (défaut : 4300)
#   $AcePanelUrl     URL publique du panel, pour les liens des emails
#   $AcePanelSuperadminPassword  mot de passe du superadmin (défaut : généré par le panel)
#   $AcePanelAdminPassword       crée aussi un compte admin avec ce mot de passe
#   $AcePanelLang    langue des messages : "fr" ou "en" (défaut : celle de Windows, anglais sinon)
#   $AcePanelEngine  moteur de conteneurs : "docker" ou "podman". Sans cette variable, le script
#                    reprend le moteur de l'installation déjà en place, et sinon il demande.
# L'agent lance le script avec les variables d'environnement ACE_PANEL_DIR et ACE_PANEL_FROM_PANEL=1.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Repo = 'Zyphro3D/pannel-ac-evo-server'
$TaskName = 'AC EVO Panel - mises a jour'
if (-not $AcePanelDir -and $env:ACE_PANEL_DIR) { $AcePanelDir = $env:ACE_PANEL_DIR }
$Dir = if ($AcePanelDir) { $AcePanelDir } else { Join-Path $env:USERPROFILE 'ace-evo-panel' }
$FromPanel = $env:ACE_PANEL_FROM_PANEL -eq '1'
$targetVersion = ''

function Write-Utf8NoBom($path, $text) {
    # docker compose et python-dotenv lisent mal un .env avec BOM (première clé corrompue)
    [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding $false))
}

function Set-Status($phase, $message = '') {
    # Avancement lu par la page « Mise à jour du panel » (mode agent seulement) ; écriture puis
    # renommage pour que la page ne lise jamais un fichier à moitié écrit
    if (-not $FromPanel) { return }
    try {
        $msg = ($message -replace '["\\]', '' -replace '\s+', ' ')
        if ($msg.Length -gt 300) { $msg = $msg.Substring(0, 300) }
        $epoch = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
        $tmpStatus = Join-Path $Dir ("update\.status-" + [guid]::NewGuid() + '.tmp')
        Write-Utf8NoBom $tmpStatus ('{"phase": "' + $phase + '", "message": "' + $msg + '", "version": "' + $targetVersion.TrimStart('v') + '", "updated_at": ' + $epoch + "}`n")
        Move-Item -Force $tmpStatus (Join-Path $Dir 'update\status.json')
    } catch { }
}

function Say($m)  { Write-Host "==> $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host " v  $m" -ForegroundColor Green }
function Warn($m) { Write-Host " !  $m" -ForegroundColor Yellow }
function Die($m)  { Write-Host " x  $m" -ForegroundColor Red; Set-Status 'error' $m; throw $m }

# Langue des messages : français si Windows est en français, anglais sinon ; $AcePanelLang = 'fr' ou
# 'en' l'impose. T 'texte français' 'english text' rend celui qui convient.
$Francais = if ($AcePanelLang -in @('fr', 'en')) { $AcePanelLang -eq 'fr' } else { (Get-UICulture).TwoLetterISOLanguageName -eq 'fr' }
function T($fr, $en) { if ($Francais) { $fr } else { $en } }

function Get-RandomHex($chars) {
    $bytes = New-Object byte[] ([math]::Ceiling($chars / 2))
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    (($bytes | ForEach-Object { $_.ToString('x2') }) -join '').Substring(0, $chars)
}

function Invoke-Native([scriptblock] $Command) {
    # Exécute docker sans que ses messages sur stderr (progression) soient pris pour des erreurs.
    # Bloc de script plutôt que liste d'arguments : PowerShell prendrait « -d » pour un de ses paramètres.
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $Command 2>&1 | ForEach-Object { "$_" } }
    finally { $ErrorActionPreference = $prev }
}

# Droits d'administration pour l'installation (pare-feu, profil réseau). Pas pour l'agent : un jeton
# élevé lancé par une tâche planifiée a sa propre session de connexion, où le gestionnaire
# d'identifiants Windows est absent et où Docker ne peut plus récupérer les images.
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin -and -not $FromPanel) { Die (T 'Lancez cette commande dans « Terminal (administrateur) » (clic droit sur Démarrer).' 'Run this command in "Terminal (Admin)" (right-click the Start button).') }

if ($FromPanel) {
    # Une seule mise à jour à la fois, même si deux agents tournent (verrou système nommé)
    $lock = New-Object Threading.Mutex($false, 'Local\AceEvoPanelUpdate')
    if (-not $lock.WaitOne(0)) { Write-Host (T 'Mise à jour déjà en cours' 'An update is already running'); return }
    # Demande déposée par le panel : seule une version X.Y.Z est acceptée, et elle est consommée tout
    # de suite (l'agent ne la rejoue pas en boucle si quelque chose échoue)
    $reqFile = Join-Path $Dir 'update\request.json'
    $req = if (Test-Path $reqFile) { [IO.File]::ReadAllText($reqFile) } else { '' }
    Remove-Item -Force $reqFile -ErrorAction SilentlyContinue
    if ($req.Length -gt 4096 -or $req -notmatch '"version":\s*"(\d+\.\d+\.\d+)"') { Die (T 'Demande de mise à jour illisible' 'Unreadable update request') }
    $AcePanelVersion = 'v' + $Matches[1]
    $AcePanelSource = $null
    $targetVersion = $AcePanelVersion
    Write-Host "──── $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') mise à jour vers $AcePanelVersion demandée depuis le panel"
}

# ── 1. Moteur de conteneurs ──────────────────────────────────────────────────
# Deux moteurs, comme sous Linux : Docker Desktop ou Podman. L'ordre de décision est le même —
# la variable d'abord, puis le moteur de l'installation DÉJÀ EN PLACE (une mise à jour ne change
# jamais de moteur ni ne pose de question), puis la question, puis ce qui est installé.
$dockerBin = 'C:\Program Files\Docker\Docker\resources\bin'
$dockerApp = 'C:\Program Files\Docker\Docker\Docker Desktop.exe'
# Podman ne se pose pas au même endroit selon la version ni selon l'installeur : le .msi de
# Podman 6 écrit dans %LOCALAPPDATA%\Programs\Podman (par utilisateur, mesuré le 21/12/2026),
# les versions précédentes et winget dans Program Files\RedHat\Podman. On ajoute les deux au
# PATH : un seul chemin en dur ferait croire Podman absent alors qu'il est bien installé.
$podmanBins = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Podman'),
    (Join-Path $env:ProgramFiles 'RedHat\Podman')
)
if ($env:Path -notlike "*$dockerBin*") { $env:Path = "$env:Path;$dockerBin" }
foreach ($b in $podmanBins) {
    if ((Test-Path $b) -and $env:Path -notlike "*$b*") { $env:Path = "$env:Path;$b" }
}

function Test-EngineCmd($exe) { [bool](Get-Command $exe -ErrorAction SilentlyContinue) }

# « docker info » lance toutes les extensions de Docker Desktop et peut rester bloqué : « version » suffit
function Test-EngineUp($exe) {
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    & $exe version --format '{{.Server.Version}}' *> $null; $r = $?
    $ErrorActionPreference = $prev; $r
}

# Ce moteur porte-t-il déjà cette installation ? (conteneur du panel connu de lui)
function Test-EngineHasPanel($exe) {
    if (-not (Test-EngineCmd $exe)) { return $false }
    if (-not (Test-EngineUp $exe)) { return $false }
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    & $exe inspect ace-panel *> $null; $r = $?
    $ErrorActionPreference = $prev; $r
}

# Pose « clé=valeur » dans une section d'un texte .wslconfig, sans toucher au reste
function Set-IniValue($text, $section, $key, $value) {
    $lines = [Collections.Generic.List[string]]@($text -split '\r?\n')
    $start = -1; $end = $lines.Count
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match '^\s*\[(.+?)\]') {
            if ($start -ge 0) { $end = $i; break }
            if ($Matches[1].Trim() -eq $section) { $start = $i }
        }
    }
    if ($start -lt 0) { return (($text.TrimEnd() + "`n[$section]`n$key=$value").TrimStart() + "`n") }
    for ($i = $start + 1; $i -lt $end; $i++) {
        if ($lines[$i] -match "^\s*$key\s*=") { $lines[$i] = "$key=$value"; return ($lines -join "`n") }
    }
    $lines.Insert($start + 1, "$key=$value")
    $lines -join "`n"
}

# Podman sous Windows : par défaut WSL ne relaie que le TCP de 127.0.0.1, donc ni le réseau ni les
# joueurs (UDP) n'atteignent le panel et le serveur. En réseau « mirrored » la machine Podman porte
# l'adresse du PC, et le pare-feu Windows continue de filtrer : seuls les ports ouverts plus bas
# passent (mesuré le 21/12/2026 : TCP et UDP reçus, port non déclaré fermé).
function Enable-WslMirrored {
    $path = Join-Path $env:USERPROFILE '.wslconfig'
    $old = if (Test-Path $path) { [IO.File]::ReadAllText($path) } else { '' }
    if ($old -match '(?mi)^\s*networkingMode\s*=\s*mirrored\s*$') { return }
    if ([Environment]::OSVersion.Version.Build -lt 22621) { Die (T 'Podman demande Windows 11 22H2 ou plus pour que le panel et le serveur soient joignables depuis le réseau. Sur cette version de Windows, utilisez Docker Desktop.' 'Podman needs Windows 11 22H2 or later for the panel and the server to be reachable from the network. On this version of Windows, use Docker Desktop.') }
    Warn (T 'Pour que les joueurs atteignent le serveur, WSL doit passer en réseau « mirrored » (fichier .wslconfig). Ce réglage vaut pour toutes vos distributions WSL, et WSL va redémarrer : ce qui y tourne sera arrêté.' 'For players to reach the server, WSL must switch to "mirrored" networking (.wslconfig file). This setting applies to all your WSL distributions, and WSL will restart: whatever runs in it will be stopped.')
    $answer = Read-Host (T 'Continuer ? [O/n]' 'Continue? [Y/n]')
    if ($answer -ne '' -and $answer -notmatch '^(o|oui|y|yes)$') { Die (T 'Installation arrêtée : rien n''a été modifié. Docker Desktop n''a pas besoin de ce réglage.' 'Installation stopped: nothing was changed. Docker Desktop does not need this setting.') }
    if ($old) { Copy-Item $path "$path.avant-ace-evo-panel" -Force }
    $new = Set-IniValue $old 'wsl2' 'networkingMode' 'mirrored'
    # Sans ce réglage, le PC ne peut pas ouvrir le panel par sa propre adresse réseau
    $new = Set-IniValue $new 'experimental' 'hostAddressLoopback' 'true'
    Write-Utf8NoBom $path $new
    Invoke-Native { & podman machine stop } | Out-Null
    Invoke-Native { & wsl --shutdown } | Out-Null
    Ok (T 'WSL en réseau « mirrored » (.wslconfig)' 'WSL in "mirrored" networking (.wslconfig)')
}

if (-not $AcePanelEngine -and $env:ACE_PANEL_ENGINE) { $AcePanelEngine = $env:ACE_PANEL_ENGINE }
$engine = ''
if ($AcePanelEngine) {
    $engine = $AcePanelEngine.ToLower()
    if ($engine -notin @('docker', 'podman')) { Die (T "Moteur inconnu : $AcePanelEngine (attendu docker ou podman)." "Unknown engine: $AcePanelEngine (expected docker or podman).") }
} elseif (Test-EngineHasPanel 'docker') {
    $engine = 'docker'; Say (T 'Installation existante sous Docker : on continue avec Docker.' 'Existing installation runs on Docker: carrying on with Docker.')
} elseif (Test-EngineHasPanel 'podman') {
    $engine = 'podman'; Say (T 'Installation existante sous Podman : on continue avec Podman.' 'Existing installation runs on Podman: carrying on with Podman.')
} elseif (-not $FromPanel -and [Environment]::UserInteractive) {
    Write-Host ''
    Write-Host (T 'Avec quoi faire tourner le panel ?' 'What should run the panel?')
    Write-Host (T '  1) Docker Desktop  (le plus répandu)' '  1) Docker Desktop  (the most common)')
    Write-Host (T '  2) Podman          (sans démon, Windows 11 22H2 ou plus)' '  2) Podman          (no daemon, Windows 11 22H2 or later)')
    $choix = Read-Host (T 'Votre choix [1]' 'Your choice [1]')
    if (-not $choix) { $choix = '1' }
    switch ($choix) {
        { $_ -in @('1', 'docker') } { $engine = 'docker' }
        { $_ -in @('2', 'podman') } { $engine = 'podman' }
        default { Die (T "Choix non reconnu : $choix (attendu 1 ou 2, ou `$AcePanelEngine = 'docker'/'podman')." "Unknown choice: $choix (expected 1 or 2, or `$AcePanelEngine = 'docker'/'podman').") }
    }
} elseif (Test-EngineCmd 'docker') { $engine = 'docker' }
elseif (Test-EngineCmd 'podman') { $engine = 'podman' }
else { $engine = 'docker' }

if ($engine -eq 'docker') {
    if (-not (Test-Path $dockerApp)) {
        Say (T 'Docker Desktop absent : installation (winget)' 'Docker Desktop is missing: installing it (winget)')
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { Die (T 'winget introuvable : installez Docker Desktop (https://www.docker.com/products/docker-desktop/) puis relancez.' 'winget not found: install Docker Desktop (https://www.docker.com/products/docker-desktop/), then run this again.') }
        winget install --id Docker.DockerDesktop -e --accept-package-agreements --accept-source-agreements
        if (-not (Test-Path $dockerApp)) { Die (T "L'installation de Docker Desktop a échoué." "Docker Desktop installation failed.") }
        Warn (T 'Docker Desktop est installé. Redémarrez Windows, ouvrez Docker Desktop une fois (accepter les conditions), puis relancez cette commande.' 'Docker Desktop is installed. Restart Windows, open Docker Desktop once (accept the terms), then run this command again.')
        return
    }
    if (-not (Test-EngineUp 'docker')) {
        Say (T 'Démarrage de Docker Desktop' 'Starting Docker Desktop')
        Start-Process $dockerApp
        $t = 0
        while (-not (Test-EngineUp 'docker') -and $t -lt 240) { Start-Sleep 5; $t += 5 }
        if (-not (Test-EngineUp 'docker')) { Die (T "Docker Desktop ne répond pas. Ouvrez-le, attendez « Engine running », puis relancez." "Docker Desktop does not answer. Open it, wait for 'Engine running', then run this again.") }
    }
} else {
    if (-not (Test-EngineCmd 'podman')) {
        Say (T 'Podman absent : installation (winget)' 'Podman is missing: installing it (winget)')
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { Die (T 'winget introuvable : installez Podman (https://podman.io/docs/installation#windows) puis relancez.' 'winget not found: install Podman (https://podman.io/docs/installation#windows), then run this again.') }
        winget install --id RedHat.Podman -e --accept-package-agreements --accept-source-agreements
        foreach ($b in $podmanBins) {
            if ((Test-Path $b) -and $env:Path -notlike "*$b*") { $env:Path = "$env:Path;$b" }
        }
        if (-not (Test-EngineCmd 'podman')) { Die (T "L'installation de Podman a échoué." "Podman installation failed.") }
    }
    if (-not $FromPanel) { Enable-WslMirrored }
    # Sous Windows, Podman travaille dans une machine WSL qu'il faut avoir créée et démarrée.
    if (-not (Test-EngineUp 'podman')) {
        $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        $liste = (& podman machine list --format '{{.Name}}' 2>$null) -join ''
        if (-not $liste) { Say (T 'Création de la machine Podman' 'Creating the Podman machine'); & podman machine init *>&1 | Out-Null }
        Say (T 'Démarrage de la machine Podman' 'Starting the Podman machine')
        & podman machine start *>&1 | Out-Null
        $ErrorActionPreference = $prev
        $t = 0
        while (-not (Test-EngineUp 'podman') -and $t -lt 240) { Start-Sleep 5; $t += 5 }
        if (-not (Test-EngineUp 'podman')) { Die (T "Podman ne répond pas (podman machine start). WSL2 est nécessaire : « wsl --install » puis relancez." "Podman does not answer (podman machine start). WSL2 is required: 'wsl --install', then run this again.") }
    }
}

$ctr = $engine
$engineName = if ($ctr -eq 'podman') { 'Podman' } else { 'Docker Desktop' }
$compose = @($ctr, 'compose')
# « podman compose » délègue à un programme externe, absent d'un Windows sans Docker Desktop. Seul
# Docker Compose v2 convient : podman-compose ne recrée pas le panel quand son image change (install.sh).
function Test-Compose {
    $v = (Invoke-Native { & $ctr compose version }) -join "`n"
    if ($ctr -eq 'podman') { return $v -match '(?i)docker compose version v?([2-9]|[1-9]\d)\.' }
    $LASTEXITCODE -eq 0
}
$env:PODMAN_COMPOSE_WARNING_LOGS = 'false'
$composeOk = Test-Compose
if (-not $composeOk -and $ctr -eq 'podman' -and (Get-Command winget -ErrorAction SilentlyContinue)) {
    Say (T 'Docker Compose absent : installation (winget, l''outil seul, sans Docker)' 'Docker Compose is missing: installing it (winget, the tool alone, without Docker)')
    winget install --id Docker.DockerCompose -e --accept-package-agreements --accept-source-agreements
    # Le PATH de cette fenêtre date d'avant l'installation : relu depuis le registre
    $env:Path = $env:Path + ';' + [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links')
    $composeOk = Test-Compose
}
if (-not $composeOk -and $ctr -eq 'podman') { Die (T "Docker Compose v2 est nécessaire à Podman : https://docs.docker.com/compose/install/standalone/ puis relancez." "Podman needs Docker Compose v2: https://docs.docker.com/compose/install/standalone/, then run this again.") }
if (-not $composeOk) { Die (T "« $ctr compose » est nécessaire et reste introuvable." "'$ctr compose' is required and still missing.") }
Ok ($ctr + ' ' + (Invoke-Native { & $ctr version --format '{{.Server.Version}}' }))

# ── 2. Récupération et vérification du panel ─────────────────────────────────
Set-Status 'download' (T "Téléchargement de $targetVersion" "Downloading $targetVersion")
# Image du panel en place : elle contient le vérificateur de signature de la version installée
# Docker préfixe l'identifiant par « sha256: », Podman non : les deux formes comptent, sinon la vérification
# de signature et le retour arrière seraient sautés sans un mot
$panelImg = (Invoke-Native { & $ctr inspect --format '{{.Image}}' ace-panel }) | Where-Object { $_ -match '^(sha256:)?[0-9a-f]{64}$' } | Select-Object -First 1
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("ace-panel-" + [guid]::NewGuid())
New-Item -ItemType Directory -Force $tmp | Out-Null
try {
    $zip = Join-Path $tmp 'panel.zip'
    if ($AcePanelSource) {
        if (-not (Test-Path $AcePanelSource)) { Die (T "Archive introuvable : $AcePanelSource" "Archive not found: $AcePanelSource") }
        Copy-Item $AcePanelSource $zip
        $tag = 'local'
        Ok (T "Archive locale : $AcePanelSource" "Local archive: $AcePanelSource")
    } else {
        # ACE_PANEL_RELEASE_BASE (.env) : autre dossier de releases, pour tester une mise à jour avant
        # publication (la signature reste exigée avec la clé du panel installé)
        $envFile = Join-Path $Dir '.env'
        $releaseBase = if ((Test-Path $envFile) -and ([IO.File]::ReadAllText($envFile) -match '(?m)^ACE_PANEL_RELEASE_BASE=(\S+)')) { $Matches[1].TrimEnd('/') } else { '' }
        if ($releaseBase -and $AcePanelVersion) {
            $tag = $AcePanelVersion
            $base = $releaseBase
        } else {
            $api = if ($AcePanelVersion) { "https://api.github.com/repos/$Repo/releases/tags/$AcePanelVersion" } else { "https://api.github.com/repos/$Repo/releases/latest" }
            $tag = (Invoke-RestMethod $api).tag_name
            if (-not $tag) { Die (T 'Version de la release illisible' 'Unreadable release version') }
            $base = "https://github.com/$Repo/releases/download/$tag"
        }
        if ($tag -notmatch '^v\d+\.\d+\.\d+([.-][A-Za-z0-9]+)*$') { Die (T "Nom de version inattendu : $tag" "Unexpected version name: $tag") }
        $targetVersion = $tag
        Say (T "Téléchargement du panel $tag" "Downloading panel $tag")
        Invoke-WebRequest -UseBasicParsing "$base/pannel-ac-evo-docker-$tag.zip" -OutFile $zip

        Set-Status 'verify' (T 'Vérification de la signature' 'Checking the signature')
        $signed = $false
        try {
            Invoke-WebRequest -UseBasicParsing "$base/latest-stable.json" -OutFile (Join-Path $tmp 'latest-stable.json')
            Invoke-WebRequest -UseBasicParsing "$base/latest-stable.json.sig" -OutFile (Join-Path $tmp 'latest-stable.json.sig')
            $haveManifest = $true
        } catch { $haveManifest = $false }
        if ($haveManifest -and $panelImg) {
            $out = Invoke-Native { & $ctr run --rm --entrypoint python -v "${tmp}:/verify:ro" $panelImg /panel/release/verify_release.py /verify/latest-stable.json /verify/latest-stable.json.sig /verify/panel.zip $tag }
            if ($LASTEXITCODE -eq 0) { $signed = $true; Ok (T 'Signature et empreinte vérifiées' 'Signature and checksum verified') }
            elseif (-not ($out -match 'No such file')) { Die ((T "Release refusée : " "Release refused: ") + (($out -join ' ') -replace '^refusé : ', '')) }
        }
        if (-not $signed) {
            # Première installation (aucun code de confiance en place) ou release sans manifeste signé
            if ($FromPanel) { Die (T "Release $tag sans signature vérifiable : mise à jour refusée" "Release $tag has no verifiable signature: update refused") }
            # Le panel installé sait vérifier une signature (v2.3.0 et suivantes) : elle devient obligatoire,
            # même pour une mise à jour lancée à la main (SHA256SUMS est publié au même endroit que l'archive).
            if ($panelImg) {
                $null = Invoke-Native { & $ctr run --rm --entrypoint test $panelImg -f /panel/release/verify_release.py }
                if ($LASTEXITCODE -eq 0) { Die (T "Release $tag sans signature vérifiable alors que le panel installé sait la vérifier : mise à jour refusée" "Release $tag has no verifiable signature, although the installed panel can check one: update refused") }
            }
            try {
                $sums = (Invoke-WebRequest -UseBasicParsing "$base/SHA256SUMS").Content
                if ($sums -is [byte[]]) { $sums = [Text.Encoding]::UTF8.GetString($sums) }
                $line = ($sums -split "`n") | Where-Object { $_ -match " pannel-ac-evo-docker-$([regex]::Escape($tag)).zip\s*$" } | Select-Object -First 1
                $expected = if ($line) { ($line -split ' ')[0].Trim() } else { '' }
                $actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
                if (-not $expected -or $expected -ne $actual) { Die (T 'Empreinte SHA-256 incorrecte : archive refusée' 'Wrong SHA-256 checksum: archive refused') }
                Ok (T 'Empreinte SHA-256 vérifiée' 'SHA-256 checksum verified')
            } catch [Net.WebException] {
                Warn (T "Pas de fichier SHA256SUMS pour $tag (release ancienne) : empreinte non vérifiée" "No SHA256SUMS file for $tag (old release): checksum not verified")
            }
        }
    }

    $src = Join-Path $tmp 'src'
    Expand-Archive -Force $zip $src
    if (-not (Test-Path (Join-Path $src 'docker-compose.yml'))) { Die (T 'Archive inattendue (pas de docker-compose.yml)' 'Unexpected archive (no docker-compose.yml)') }

    $firstInstall = -not (Test-Path (Join-Path $Dir '.env'))

    # ── 3. Sauvegarde pour le retour arrière (mise à jour seulement) ─────────
    # Code (hors données de l'utilisateur) et images en place : restaurés si la nouvelle version ne se
    # construit pas ou si le panel ne répond plus. Rangés hors du dossier update/ partagé avec le panel.
    $rollback = $false
    if (-not $firstInstall -and $panelImg) {
        $rb = Join-Path $Dir '.rollback\code'
        Remove-Item -Recurse -Force (Join-Path $Dir '.rollback') -ErrorAction SilentlyContinue
        robocopy $Dir $rb /E /NFL /NDL /NJH /NJS /NP /XD aceserver media update .rollback logs data .git /XF .env update.log docker-compose.override.yml | Out-Null
        if ($LASTEXITCODE -ge 8) { Die (T 'Sauvegarde du code impossible' 'Could not back up the code') }
        $panelName = (Invoke-Native { & $ctr inspect --format '{{.Config.Image}}' ace-panel }) | Select-Object -First 1
        $serverImg = (Invoke-Native { & $ctr inspect --format '{{.Image}}' ace-server }) | Where-Object { $_ -match '^(sha256:)?[0-9a-f]{64}$' } | Select-Object -First 1
        $serverName = if ($serverImg) { (Invoke-Native { & $ctr inspect --format '{{.Config.Image}}' ace-server }) | Select-Object -First 1 } else { '' }
        # Un tag garde les images en place : sans lui, une image qui perd son nom à la construction
        # est effacée dès qu'aucun container ne l'utilise (stockage containerd de Docker)
        # (par le nom : avant la construction il désigne l'image en service ; l'identifiant renvoyé
        # par « & $ctr inspect » d'un container n'est pas accepté par « & $ctr tag » avec containerd)
        Invoke-Native { & $ctr tag $panelName ace-evo-panel-rollback:panel } | Out-Null
        if ($serverImg) { Invoke-Native { & $ctr tag $serverName ace-evo-panel-rollback:server } | Out-Null }
        $rollback = $true
    }

    New-Item -ItemType Directory -Force $Dir | Out-Null
    # Les données de l'utilisateur ne sont pas dans l'archive (.env, base, configurations, fichiers du jeu) :
    # la copier par-dessus remplace le code et garde tout le reste.
    Copy-Item -Recurse -Force (Join-Path $src '*') $Dir
    Ok (T "Panel $tag copié dans $Dir" "Panel $tag copied to $Dir")
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
Set-Location $Dir

# ── 4. Réglages (première installation seulement) ────────────────────────────
New-Item -ItemType Directory -Force 'aceserver\configs', 'media', 'update' | Out-Null
# Ce fichier doit exister avant le démarrage (sinon Docker crée un dossier à sa place)
if ((Test-Path 'docker-compose.override.yml' -PathType Container)) { Remove-Item 'docker-compose.override.yml' }
if (-not (Test-Path 'docker-compose.override.yml')) { Write-Utf8NoBom (Join-Path $Dir 'docker-compose.override.yml') '' }
# Override écrit par une version antérieure à 2.3.0 : volumes Wine des serveurs additionnels déclarés
# « external » sans leur vrai nom, compose refusait alors tout le projet. Le nouveau panel le régénère
# correctement, mais seulement une fois démarré : on le répare ici, une fois, à partir du volume Wine
# du serveur principal (ex. ace-evo-panel_wine_prefix → …_wine_prefix_2).
$overridePath = Join-Path $Dir 'docker-compose.override.yml'
$override = [IO.File]::ReadAllText($overridePath)
if ($override -match '(?m)^    external: true\r?$' -and $override -notmatch '(?m)^    name: ') {
    $refVol = (Invoke-Native { & $ctr inspect ace-server --format '{{range .Mounts}}{{if eq .Destination "/root/.wine"}}{{.Name}}{{end}}{{end}}' }) | Select-Object -First 1
    if ($refVol -and $refVol -notmatch 'Error') {
        $fixed = [regex]::Replace($override, '(?m)^  wine_prefix_(\d+):\r?\n    external: true\r?$', { param($m) $m.Value + "`n    name: $refVol" + '_' + $m.Groups[1].Value })
        Write-Utf8NoBom $overridePath $fixed
        Ok (T 'Fichier override réparé (noms des volumes des serveurs additionnels)' 'Override file repaired (volume names of the additional servers)')
    }
}

$envText = if (Test-Path '.env') { [IO.File]::ReadAllText((Join-Path $Dir '.env')) } else { '' }
$port = if ($AcePanelPort) { "$AcePanelPort" } elseif ($envText -match '(?m)^PANEL_PORT=(\d+)') { $Matches[1] } else { '4300' }
$ip = (Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway } | Select-Object -First 1).IPv4Address.IPAddress
if (-not $ip) { $ip = 'localhost' }

if ($firstInstall) {
    # Aucun secret ici : la clé de session et le mot de passe du premier accès sont générés par le
    # panel à son premier démarrage (config.py et app/__init__.py), hors de tout fichier de réglages.
    $values = @{
        RESULTS_INGEST_SECRET = Get-RandomHex 32
        PANEL_PORT            = $port
        PANEL_URL             = if ($AcePanelUrl) { "$AcePanelUrl" } else { "http://${ip}:$port" }
        SESSION_COOKIE_SECURE = 'false'
    }
    $lines = [IO.File]::ReadAllLines((Join-Path $Dir '.env.example')) | ForEach-Object {
        $k = ($_ -split '=', 2)[0]
        if ($_ -notmatch '^\s*#' -and $values.ContainsKey($k)) { "$k=$($values[$k])" } else { $_ }
    }
    Write-Utf8NoBom (Join-Path $Dir '.env') (($lines -join "`n") + "`n")
    # Témoin retiré une fois les identifiants affichés : si cette installation s'arrête avant la fin
    # (construction, Docker Desktop), la suivante trouve le .env mais affiche quand même les identifiants
    Write-Utf8NoBom (Join-Path $Dir '.credentials-pending') ''
    Ok (T 'Réglages de départ créés (.env) — aucun secret dedans' 'Starting settings created (.env) - no secret in it')
} else {
    Ok (T 'Réglages existants conservés (.env)' 'Existing settings kept (.env)')
}

# Podman : socket de son API DANS la machine Podman (sans privilège par défaut, donc pas celui de root),
# et politique de relance que podman-restart sait reprendre. Lus par docker-compose.yml.
if ($ctr -eq 'podman') {
    $sock = ((Invoke-Native { & podman info --format '{{.Host.RemoteSocket.Path}}' }) | Select-Object -Last 1) -replace '^unix://', ''
    if ($sock -notmatch '^/\S+\.sock$') { Die (T "Socket de l'API Podman introuvable (podman info) : $sock" "Podman API socket not found (podman info): $sock") }
    $envPath = Join-Path $Dir '.env'
    $envNow = [IO.File]::ReadAllText($envPath) -replace '(?m)^CONTAINER_(SOCK|RESTART)=.*\n?', ''
    Write-Utf8NoBom $envPath ($envNow.TrimEnd() + "`nCONTAINER_SOCK=$sock`nCONTAINER_RESTART=always`n")
}

# Mots de passe imposés en variable : transmis au conteneur par l'environnement de & $ctr compose
# (docker-compose.yml, service panel), donc sans jamais être écrits dans un fichier. Ils ne servent
# qu'au 1er démarrage : ensuite les comptes sont en base et ces variables sont ignorées.
if ($AcePanelSuperadminPassword) { $env:SUPERADMIN_PASSWORD = "$AcePanelSuperadminPassword" }
if ($AcePanelAdminPassword)      { $env:ADMIN_PASSWORD = "$AcePanelAdminPassword" }

# ── 5. Pare-feu Windows : panel et serveur de jeu joignables depuis le réseau ─
# (installation à la main seulement : l'agent n'a pas les droits, et les règles existent déjà)
if (-not $FromPanel) {
    $netProfile = Get-NetConnectionProfile | Where-Object { $_.IPv4Connectivity -ne 'Disconnected' } | Select-Object -First 1
    if ($netProfile -and $netProfile.NetworkCategory -eq 'Public') {
        Warn (T "Le réseau « $($netProfile.Name) » est classé Public : Windows y bloque le panel et le serveur de jeu." "The network '$($netProfile.Name)' is set to Public: Windows blocks the panel and the game server on it.")
        $answer = Read-Host (T 'Le classer en réseau Privé (réseau de confiance, ex. à la maison) ? [O/n]' 'Set it to Private (a trusted network, e.g. at home)? [Y/n]')
        if ($answer -eq '' -or $answer -match '^(o|oui|y|yes)$') {
            Set-NetConnectionProfile -InterfaceIndex $netProfile.InterfaceIndex -NetworkCategory Private
            Ok (T 'Réseau classé Privé' 'Network set to Private')
        } else {
            Warn (T 'Réseau laissé en Public : le panel ne sera joignable que depuis cette machine.' 'Network left as Public: the panel will only be reachable from this machine.')
        }
    }
    Get-NetFirewallRule -Name 'ace-evo-panel-*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -Name 'ace-evo-panel-tcp' -DisplayName 'AC EVO Panel (TCP)' -Direction Inbound -Protocol TCP `
        -LocalPort $port, 9700, 8081 -Action Allow -Profile Private, Domain | Out-Null
    New-NetFirewallRule -Name 'ace-evo-panel-udp' -DisplayName 'AC EVO Panel (UDP)' -Direction Inbound -Protocol UDP `
        -LocalPort 9700 -Action Allow -Profile Private, Domain | Out-Null
    Ok (T "Pare-feu : TCP $port, 9700, 8081 et UDP 9700 ouverts (réseaux privés)" "Firewall: TCP $port, 9700, 8081 and UDP 9700 opened (private networks)")
}

# ── 6. Construction et démarrage ─────────────────────────────────────────────
# Serveurs de jeu en marche avant la mise à jour : seuls eux sont relancés ensuite (un serveur
# arrêté ne doit pas se retrouver démarré, et inscrit dans la liste publique, par une mise à jour)
$runningBefore = @(Invoke-Native { & $ctr compose ps --services --status running })
$start = @('panel', 'dockerproxy') + @($runningBefore | Where-Object { $_ -and $_ -notin 'panel', 'dockerproxy' -and $_ -notlike 'server_*' })

# Serveurs additionnels créés par le panel (API Docker) plutôt que par compose : compose ne les
# reconnaît pas comme les siens (étiquettes incomplètes, sans « config-hash ») et refuse de créer
# server_N sous le même nom. Ils sont retirés puis recréés par compose avec le même volume Wine et le
# même dossier de jeu (rien n'est perdu) ; ceux qui tournaient sont relancés.
$overrideText = [IO.File]::ReadAllText((Join-Path $Dir 'docker-compose.override.yml'))
foreach ($m in [regex]::Matches($overrideText, '(?m)^  (server_\d+):\r?\n    image: .*\r?\n    container_name: (\S+)')) {
    $svc = $m.Groups[1].Value; $name = $m.Groups[2].Value
    if (-not ((Invoke-Native { & $ctr inspect --format '{{.Name}}' $name }) -match '^/')) { continue }   # container absent
    $hash = (Invoke-Native { & $ctr inspect --format '{{index .Config.Labels "com.docker.compose.config-hash"}}' $name }) | Select-Object -First 1
    $label = (Invoke-Native { & $ctr inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' $name }) | Select-Object -First 1
    if ((Invoke-Native { & $ctr inspect --format '{{.State.Running}}' $name }) -contains 'true') { $start += $svc }
    if (-not $hash -or $label -ne $svc) {
        Invoke-Native { & $ctr rm -f $name } | Out-Null
        Ok (T "Serveur additionnel $name repris par & $ctr compose" "Additional server $name taken over by & $ctr compose")
    }
}

function Wait-Panel {
    $deadline = (Get-Date).AddMinutes(5)
    while ((Get-Date) -lt $deadline) {
        # 127.0.0.1 et pas localhost : en réseau WSL « mirrored », ::1 est essayé d'abord et expire
        try { Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$port/login" -TimeoutSec 5 | Out-Null; return $true } catch { Start-Sleep 5 }
    }
    return $false
}

function Undo-Update($reason) {
    Warn (T "$reason : retour à la version précédente" "${reason}: back to the previous version")
    Set-Status 'rollback' $reason
    # Copy-Item écrase toujours (robocopy saute un fichier de même taille et même date, même avec /IS)
    Copy-Item -Recurse -Force (Join-Path $Dir '.rollback\code\*') $Dir
    Invoke-Native { & $ctr tag ace-evo-panel-rollback:panel $panelName } | Out-Null
    if ($serverImg) { Invoke-Native { & $ctr tag ace-evo-panel-rollback:server $serverName } | Out-Null }
    # --force-recreate : seul le contenu de l'image a changé, compose garderait le container cassé
    Invoke-Native { & $ctr compose up -d --no-build --force-recreate @start } | Out-Null
    Wait-Panel | Out-Null
    Set-Status 'rolled_back' $reason
    Write-Host (T " x  Mise à jour annulée ($reason) : version précédente rétablie" " x  Update cancelled ($reason): previous version restored") -ForegroundColor Red
    throw (T "Mise à jour annulée ($reason)" "Update cancelled ($reason)")
}

Set-Status 'build' (T "Construction de $tag" "Building $tag")
Say (T 'Construction et démarrage (premier lancement : environ 10 minutes)' 'Building and starting (first run: about 10 minutes)')
$env:GIT_HASH = $tag
$out = Invoke-Native { & $ctr compose up --build --no-start --remove-orphans }
if ($LASTEXITCODE -ne 0) {
    $out | Select-Object -Last 10 | ForEach-Object { "    $_" }
    if ($rollback) { Undo-Update (T 'construction impossible' 'build failed') }
    Die (T 'La construction a échoué (voir ci-dessus).' 'The build failed (see above).')
}
Set-Status 'restart' (T 'Redémarrage du panel' 'Restarting the panel')
$out = Invoke-Native { & $ctr compose up -d @start }
$out | Select-Object -Last 5 | ForEach-Object { "    $_" }
if ($LASTEXITCODE -ne 0) { if ($rollback) { Undo-Update (T 'démarrage impossible' 'start failed') }; Die (T '& $ctr compose up a échoué (voir ci-dessus).' '& $ctr compose up failed (see above).') }

Say (T 'Attente du panel' 'Waiting for the panel')
if (-not (Wait-Panel)) {
    if ($rollback) { Undo-Update (T 'le panel ne répond pas après la mise à jour' 'the panel does not answer after the update') }
    Die (T "Le panel ne répond pas : & $ctr compose -f `"$Dir\docker-compose.yml`" logs panel" "The panel does not answer: & $ctr compose -f `"$Dir\docker-compose.yml`" logs panel")
}

# ── 7. Agent de mise à jour : le bouton du panel relance ce script ───────────
# Tâche planifiée à l'ouverture de session (Docker Desktop ne tourne que dans la session de
# l'utilisateur), avec ses droits normaux : une boucle discrète vérifie toutes les 30 s si le panel
# a déposé une demande et lance alors ce script, dans un processus séparé.
$agent = Join-Path $Dir 'update-agent.ps1'
# install.ps1 est lu explicitement en UTF-8 : Windows PowerShell lirait un fichier sans BOM en ANSI
# (accents des messages affichés par le panel). L'agent lui-même est écrit avec BOM pour la même raison.
# Apostrophes du chemin (C:\Users\D'Artagnan) doublées : il est écrit entre apostrophes dans l'agent
$q = [Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent($Dir)
# Podman : rien ne démarre sa machine à l'ouverture de session (Docker Desktop, lui, le fait). L'agent
# s'en charge, puis relance les conteneurs en « restart: always » (pas de podman-restart.service : l'activer
# par « podman machine ssh » a bloqué l'installation sans fin, mesuré le 21/12/2026).
$agentStart = ''
if ($ctr -eq 'podman') {
    $podmanExe = [Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent((Get-Command podman).Source)
    $agentStart = "& '$podmanExe' machine start *> `$null`n& '$podmanExe' start --all --filter restart-policy=always *> `$null`n"
}
$agentText = @"
# Agent de mise à jour du panel AC EVO (écrit par install.ps1) : ne pas modifier.
`$env:ACE_PANEL_DIR = '$q'
`$env:ACE_PANEL_FROM_PANEL = '1'
`$run = "& ([scriptblock]::Create([IO.File]::ReadAllText('$q\install.ps1', [Text.Encoding]::UTF8)))"
${agentStart}while (`$true) {
    if (Test-Path '$q\update\request.json') {
        try {
            Start-Process powershell.exe -Wait -WindowStyle Hidden -RedirectStandardOutput '$q\update.log' ``
                -RedirectStandardError '$q\update-errors.log' ``
                -ArgumentList "-NoProfile -ExecutionPolicy Bypass -Command ```"`$run```""
        } catch { }
    }
    Start-Sleep 30
}
"@
[IO.File]::WriteAllText($agent, $agentText, (New-Object Text.UTF8Encoding $true))
if (-not $FromPanel) {
    # Pas pendant une mise à jour demandée par le panel : arrêter la tâche tuerait ce script lui-même
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$agent`""
    # Identité réelle (MACHINE\compte) : $env:USERDOMAIN vaut « WORKGROUP » dans certaines sessions
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $me
    $principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
    # Priority 4 = priorité normale : par défaut (7), Windows freine disque et mémoire, et docker met 20 à 60 fois plus longtemps
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -Priority 4 -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    $epoch = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    Write-Utf8NoBom (Join-Path $Dir 'update\agent.json') ('{"agent": "scheduled-task", "installed_at": ' + $epoch + "}`n")
    Ok (T 'Mise à jour depuis le panel activée (tâche planifiée à l''ouverture de session)' 'Updates from the panel enabled (scheduled task at logon)')
}

Remove-Item -Recurse -Force (Join-Path $Dir '.rollback') -ErrorAction SilentlyContinue
Invoke-Native { & $ctr rmi ace-evo-panel-rollback:panel ace-evo-panel-rollback:server } | Out-Null
Set-Status 'done' (T "Panel $tag en ligne" "Panel $tag online")
Write-Host ''
Ok (T "Panel AC EVO $tag en ligne : http://${ip}:$port" "AC EVO panel $tag online: http://${ip}:$port")
$pending = Join-Path $Dir '.credentials-pending'
if (-not $FromPanel -and (Test-Path $pending)) {
    # data\ est un volume Docker : le mot de passe généré se lit dans le conteneur, pas sur la machine.
    $acces = (Invoke-Native { & $ctr compose exec -T panel cat /panel/data/premier-acces.txt }) -join "`n"
    $superPw = if ($acces -match '(?m)^\s*mot de passe[^:]*:\s*(.+)$') { $Matches[1].Trim() } else { T '<celui que vous avez fourni>' '<the one you provided>' }
    $superUser = if ($acces -match '(?m)^\s*utilisateur[^:]*:\s*(.+)$') { $Matches[1].Trim() } else { 'superadmin' }
    if ($Francais) { Write-Host @"

   Identifiants (à changer dans le panel) :
     superadmin : $superUser / $superPw

   Étape suivante : connectez-vous en superadmin, le panel propose de télécharger le serveur
   ACE EVO (il suffit de votre compte Steam). Ports à rediriger sur la box vers cette machine
   pour les joueurs : 9700 TCP+UDP et 8081 TCP. $engineName doit rester lancé.
"@
    } else { Write-Host @"

   Credentials (change them in the panel):
     superadmin: $superUser / $superPw

   Next step: log in as superadmin, the panel offers to download the ACE EVO server
   (your Steam account is all you need). Ports to forward on your router to this machine
   for players: 9700 TCP+UDP and 8081 TCP. $engineName must keep running.
"@
    }
    Remove-Item -Force $pending -ErrorAction SilentlyContinue
}
