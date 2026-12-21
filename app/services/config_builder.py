"""
Build the exact -serverconfig and -seasondefinition args from server_launcher.json.
Structures reverse-engineered by decoding working args from ServerLauncher.exe.
"""
import logging

from app.services.encoder import encode_serverconfig, encode_seasondefinition

log = logging.getLogger(__name__)


def _tod(sess: dict) -> dict:
    return {
        "year": 2024, "month": 8, "day": 15,
        "hour": sess.get("Hour", 16),
        "minute": sess.get("Minute", 0),
        "second": 0,
        "time_multiplier": sess.get("TimeMultiplier", 1),
    }


# Freeroam (serveur 0.10) : clés relevées dans ServerLauncher 27201407 (Utils.cs)
FREEROAM_TYPE = "GameModeType_FREEROAM"
FREEROAM_TRACK_VALUE = "Eifel|Freeroam|Freeroam|0"   # seule carte freeroam livrée (events_freeroam.json)
FREEROAM_TRAFFIC_MODES = ("FreeRoamTrafficMode_Standard", "FreeRoamTrafficMode_Realistic")
FREEROAM_TRAFFIC_QUANTITIES = ("FreeRoamTrafficQuantity_Off", "FreeRoamTrafficQuantity_Low",
                               "FreeRoamTrafficQuantity_Medium", "FreeRoamTrafficQuantity_High")
# Expérience : clé « freeroam_experience » du serveur (absente du lanceur Kunos ; sans elle, pas de mode Easy)
FREEROAM_EXPERIENCES = ("FreeRoamExperience_Easy", "FreeRoamExperience_Realistic")
# Noms du lanceur Kunos (Sessions.FreeroamSession.*), sauf Experience (propre au panel)
FREEROAM_DEFAULTS = {"Hour": 14, "Minute": 0, "TimeMultiplier": 1, "Experience": FREEROAM_EXPERIENCES[0],
                     "SelectedTrafficModeValue": FREEROAM_TRAFFIC_MODES[0],
                     "SelectedTrafficQuantityValue": FREEROAM_TRAFFIC_QUANTITIES[2],
                     "EnableTrafficCollisions": True, "SelectedSpawnValue": None}


def freeroam_settings(raw: dict | None) -> dict:
    """Réglages freeroam complétés et bornés (valeurs inconnues → défaut ; le serveur plante sur une
    valeur d'énumération qu'il ne connaît pas). Point d'apparition gardé par son nom, comme le lanceur."""
    raw = raw if isinstance(raw, dict) else {}
    out = dict(FREEROAM_DEFAULTS)
    out["Hour"] = _clamp(raw.get("Hour"), 0, 23, out["Hour"])
    out["Minute"] = _clamp(raw.get("Minute"), 0, 59, out["Minute"])
    out["TimeMultiplier"] = _clamp(raw.get("TimeMultiplier"), 1, 48, out["TimeMultiplier"])
    if raw.get("Experience") in FREEROAM_EXPERIENCES:
        out["Experience"] = raw["Experience"]
    if raw.get("SelectedTrafficModeValue") in FREEROAM_TRAFFIC_MODES:
        out["SelectedTrafficModeValue"] = raw["SelectedTrafficModeValue"]
    if raw.get("SelectedTrafficQuantityValue") in FREEROAM_TRAFFIC_QUANTITIES:
        out["SelectedTrafficQuantityValue"] = raw["SelectedTrafficQuantityValue"]
    if "EnableTrafficCollisions" in raw:
        out["EnableTrafficCollisions"] = raw["EnableTrafficCollisions"] in (True, 1, "1", "true", "on")
    if isinstance(raw.get("SelectedSpawnValue"), str) and raw["SelectedSpawnValue"].strip():
        out["SelectedSpawnValue"] = raw["SelectedSpawnValue"].strip()[:80]
    return out


def _freeroam_spawns() -> list:
    """Points d'apparition de la carte freeroam (events_freeroam.json du serveur installé). Lu sans
    contexte Flask : le lancement peut venir d'un thread (watchdog, planificateur)."""
    import json
    from config import Config
    try:
        with open(Config.EVENTS_FREEROAM_JSON_PATH, encoding="utf-8") as f:
            events = json.load(f).get("events") or []
    except (OSError, ValueError, AttributeError):
        return []
    return (events[0].get("spawns") or []) if events and isinstance(events[0], dict) else []


def freeroam_spawn_park(name: str | None, spawns: list) -> int:
    """Numéro envoyé au serveur (freeroam_spawn_park) : rang du point nommé dans la liste du jeu
    (events_freeroam.json), 0 si inconnu, comme le lanceur (IndexOf, au moins 0)."""
    names = [sp.get("name") for sp in spawns if isinstance(sp, dict)]
    return names.index(name) if name in names else 0


# Lanceur Kunos 0.10 (Utils.cs, 27201407) : départ lancé et aides imposées par serveur.
RACE_START_MODES = ("Standing_Grid", "RollingStart_Short", "RollingStart_Full")
# Aides : nom dans la config du lanceur (Event.<…>Value, lu tel quel dans un fichier du lanceur)
# → clé du serveur dans asssist_preset. L'allumage est inversé (AutomaticIgnition → manual_ignition).
LAUNCHER_ASSISTS = (
    ("AutomaticGearboxValue", "automatic_gearbox"), ("AutomaticClutchValue", "automatic_clutch"),
    ("AutomaticIgnitionValue", "manual_ignition"), ("AutomaticClutchOnStartValue", "automatic_clutch_on_start"),
    ("AutomaticPitLimiterValue", "automatic_pit_limiter"), ("AutomaticThrottleBlipValue", "automatic_blip"),
    ("AutomaticHeadlightsValue", "automatic_lights"), ("AutomaticWipersValue", "automatic_wipers"),
    ("IdealLineValue", "ideal_line"), ("StandingStartAssistValue", "standing_start_assist"),
)
ASSIST_VALUES = ("RacingSetting_ON", "RacingSetting_OFF", "RacingSetting_FREE")
_INVERT = {"RacingSetting_ON": "RacingSetting_OFF", "RacingSetting_OFF": "RacingSetting_ON"}


def assist_preset(event: dict) -> dict:
    """Aides (clé serveur « asssist_preset », sic), comme le lanceur Kunos (Utils.cs) : toujours envoyées,
    lues dans Event.<Aide>Value (ON/OFF/FREE), Event.StabilityControl (0-100) + StabilityControlBypass
    (vrai par défaut = libre), Event.DamageRate (0-100 ; le lanceur ignore DamageRateBypass)."""
    out = {"type": "AssistPresetListType_CUSTOM"}
    for launcher_key, server_key in LAUNCHER_ASSISTS:
        v = event.get(launcher_key) if event.get(launcher_key) in ASSIST_VALUES else "RacingSetting_FREE"
        out[server_key] = _INVERT.get(v, v) if server_key == "manual_ignition" else v
    out.update({"stability_control_min": 0.0, "stability_control_max": 1.0, "stability_control": 0.0,
                "damage_rate": (_clamp(event.get("DamageRate"), 0, 100, 100) - 100) * 0.01})
    if event.get("StabilityControlBypass", True) is False:
        stab = _clamp(event.get("StabilityControl"), 0, 100, 0) * 0.01
        out["stability_control_min"] = out["stability_control_max"] = out["stability_control"] = stab
    return out


# Types de session pour lesquels le serveur de jeu attend la configuration complète (practice +
# qualification + warmup + course), comme pour un week-end de course. Vérifié sur banc d'essai
# (serveur 0.9.x) : course instantanée, tour lancé, rallye, A vers B et test drive. Seule la course
# instantanée utilise ces durées/heures ; les quatre autres ont une durée et une heure fixées par le
# jeu (1 h, 1 tour/3 min 15, 10 min, 10 min) qu'aucun réglage ne modifie.
SINGLE_SESSION_MODES = {
    "GameModeType_INSTANT_RACE", "GameModeType_HOTLAP", "GameModeType_RALLY",
    "GameModeType_A_TO_B", "GameModeType_TEST_DRIVE",
}
FULL_CONFIG_TYPES = {"GameModeType_RACE_WEEKEND"} | SINGLE_SESSION_MODES
# Types contenant une session « course » (seule à recevoir tours, arrêt obligatoire et sanctions perso)
RACE_TYPES = {"GameModeType_RACE_WEEKEND", "GameModeType_INSTANT_RACE"}


def _clamp(value, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def race_rules(race: dict) -> dict:
    """Réglages de course optionnels (tous désactivés par défaut), lus dans RaceSession.

    Chacun a été vérifié sur un vrai serveur de jeu en lisant la session qu'il construit :
      - course au nombre de tours : ``race_duration`` = tours + ``race_duration_type`` LAPS ;
      - arrêt obligatoire (course au temps d'au moins 1200 s) : fenêtre de ``pit_window`` secondes centrée au milieu de la course ;
      - pénalités personnalisées : roues dehors pour une coupure, avertissements avant sanction,
        durée de la sanction.
    Retourne les clés à ajouter à ``game_config`` (vide si rien n'est activé)."""
    out: dict = {}
    by_laps = bool(race.get("RaceByLaps")) and _clamp(race.get("Laps"), 0, 999, 0) > 0
    if by_laps:
        out["race_duration"] = _clamp(race.get("Laps"), 1, 999, 1)
        out["race_duration_type"] = "GameModeSelectionDuration_LAPS"
    # Arrêt obligatoire : réservé aux courses au temps. Vérifié : en course au tour le serveur
    # calcule la fenêtre à partir du nombre de tours lu comme des secondes (ex. 8 tours : de
    # −146 s à +154 s), donc une fenêtre fausse dès le départ.
    # Le lanceur de Kunos ne le propose qu'à partir de 20 minutes (1200 s) : même règle ici.
    if race.get("MandatoryPitStop") and not by_laps and _clamp(race.get("Length"), 0, 10**6, 300) >= 1200:
        out["mandatory_pit_stop"] = True
        out["requires_tyre_change"] = bool(race.get("PitStopTyreChange"))
        out["requires_refuelling"] = bool(race.get("PitStopRefuel"))
        out["pit_window"] = _clamp(race.get("PitWindow"), 10, 7200, 600)
    return out


def custom_penalties(race: dict) -> dict:
    """Sanctions personnalisées (options de RaceSession, désactivées par défaut)."""
    if not race.get("CustomPenalties"):
        return {}
    return {
        "enable_custom_penalities": True,   # (sic) orthographe du serveur de jeu
        "car_cut_tyres_out":        _clamp(race.get("CarCutTyresOut"), 1, 4, 3),
        "warning_trigger_countdown": _clamp(race.get("WarningCountdown"), 1, 20, 3),
        "time_penalty_ms":          _clamp(race.get("TimePenaltySeconds"), 1, 120, 5) * 1000,
    }


def _results_url_for(server_id: int) -> str:
    from app.services.server_config import _results_post_url   # import local : évite une boucle
    return _results_post_url(server_id)


def _results_dir_for(server_id: int) -> str:
    """Dossier où le serveur de jeu écrit ses fichiers de résultats : un par serveur
    (results/server-<id> dans le dossier de jeu, partagé avec le panel), vu par le jeu.
    Sans results_path le serveur n'écrit aucun fichier (le lanceur Kunos le renseigne
    toujours) : tout reposait sur le seul POST de fin de séance."""
    import os
    base = os.environ.get("ACESERVER_DIR", "/aceserver")
    local = os.path.join(base, "results", f"server-{server_id}")
    try:
        os.makedirs(local, exist_ok=True)
    except OSError:
        pass        # dossier absent (tests) : le serveur de jeu le crée ou n'écrit pas
    # Séparateur final obligatoire : le serveur colle le nom du fichier au chemin tel quel
    # (sans lui, il écrit results/server-1results_….json, que le scan ne voit pas ; essai 10/12).
    if os.environ.get("DEPLOY_MODE", "native") == "native":
        return os.path.join(local, "")                  # serveur Windows : chemin tel quel
    return "Z:" + local.replace("/", "\\") + "\\"       # Wine : / est le lecteur Z:


def build_launch_args(config: dict,
                      tcp_listener: int | None = None,
                      udp_listener: int | None = None,
                      server_name:  str | None = None,
                      server_id:    int | None = None) -> tuple[str, str]:
    """Build launch args from config.
    tcp_listener / udp_listener override the external port announced to Kunos
    while the internal bind port stays at TcpPort/UdpPort (always 9700 in Docker).
    server_name overrides the in-game server name for multi-server setups.
    server_id : l'URL de résultats est refaite pour CE serveur. La config de la
    bibliothèque peut porter un « ?server_id=1 » figé (configs créées avant le
    multi-serveur) : sans ça, le serveur 2 envoyait ses résultats au nom du serveur 1.
    """
    server   = config["Server"]
    event    = config["Event"]
    sessions = config["Sessions"]

    # ── serverconfig ────────────────────────────────────────────────────────
    selected_cars = [
        c for c in event.get("Cars", [])
        if c.get("IsSelected") or c.get("is_selected")
    ]

    # Contrôle d'accès (option) : fichier d'engagés généré par le panel POUR CE SERVEUR, sauf si
    # l'admin a fixé lui-même un chemin (SERVER_ENTRY_LIST_PATH), qui reste prioritaire.
    entry_list_path = server.get("EntryListPath", "")
    try:
        from app.services import access_control
        if access_control.enabled(server_id) and not entry_list_path:
            entry_list_path = access_control.prepare_file(server_id) or entry_list_path
    except Exception as exc:          # ne jamais empêcher un démarrage de serveur
        log.warning("contrôle d'accès ignoré : %s", exc)

    server_dict = {
        "server_tcp_listener_port": tcp_listener if tcp_listener else server["TcpPort"],
        "server_udp_listener_port": udp_listener if udp_listener else server["UdpPort"],
        "server_tcp_internal_port": server["TcpPort"],
        "server_udp_internal_port": server["UdpPort"],
        "server_http_port": server.get("HttpPort", 8081),
        "server_name": server_name if server_name else server["ServerName"],
        "max_players": server["MaxPlayers"],
        "cycle": server.get("IsCycleEnabled", True),
        "allowed_cars_list_full": [
            {
                "car_name": c["name"],
                "ballast": int(c.get("Ballast", c.get("ballast", 0))),
                "restrictor": float(c.get("Restrictor", c.get("restrictor", 0.0))),
            }
            for c in selected_cars
        ],
        "driver_password": server.get("DriverPassword", ""),
        "spectator_password": server.get("SpectatorPassword", ""),
        "admin_password": server.get("AdminPassword", ""),
        "type": server.get("SelectedServerTypeValue", "MultiplayerServerListSessionType_RANKED"),
        "tuning_type": server.get("SelectedTuningTypeValue", "TuningAllowed"),
        "entry_list_path": entry_list_path,
        "results_path": server.get("ResultsPath") or (_results_dir_for(server_id) if server_id else ""),
        "results_post_url": _results_url_for(server_id) if server_id else server.get("ResultsPostUrl", ""),
    }

    # ── seasondefinition ─────────────────────────────────────────────────────
    game_type = event.get("SelectedSessionTypeValue", "GameModeType_PRACTICE")
    track_value  = event.get("SelectedTrackValue", "")
    if game_type == FREEROAM_TYPE:
        track_value = FREEROAM_TRACK_VALUE   # la liste des circuits de l'écran ne vaut pas en freeroam
    parts        = track_value.split("|")
    track        = parts[0] if len(parts) > 0 else ""
    layout       = parts[1] if len(parts) > 1 else ""
    event_name   = parts[2] if len(parts) > 2 else ""
    track_length = parts[3] if len(parts) > 3 else "0"


    if game_type in FULL_CONFIG_TYPES:
        practice = sessions.get("PracticeSession", {})
        qualify  = sessions.get("QualifyingSession", {})
        warmup   = sessions.get("WarmupSession", {})
        race     = sessions.get("RaceSession", {})
        game_config = {
            "practice_duration":                      practice.get("Length", 300),
            "practice_time_of_day":                   _tod(practice),
            "practice_overtime_waiting_next_session":  practice.get("OvertimeWaitingNextSession", 10),
            "practice_max_wait_to_box":               practice.get("MaxWaitToBox", 10),
            "qualify_duration":                       qualify.get("Length", 300),
            "qualify_time_of_day":                    _tod(qualify),
            "qualify_overtime_waiting_next_session":   qualify.get("OvertimeWaitingNextSession", 10),
            "qualify_max_wait_to_box":                qualify.get("MaxWaitToBox", 10),
            "warmup_duration":                        warmup.get("Length", 300),
            "warmup_time_of_day":                     _tod(warmup),
            "warmup_overtime_waiting_next_session":    warmup.get("OvertimeWaitingNextSession", 10),
            "warmup_max_wait_to_box":                 warmup.get("MaxWaitToBox", 10),
            "race_duration":                          race.get("Length", 300),
            "race_duration_type":                     "GameModeSelectionDuration_TIME",
            "race_time_of_day":                       _tod(race),
            "race_overtime_waiting_next_session":      race.get("OvertimeWaitingNextSession", 10),
            "race_max_wait_to_box":                   race.get("MaxWaitToBox", 10),
            "min_waiting_for_players":                race.get("MinWaitingForPlayers", 10),
            "max_waiting_for_players":                race.get("MaxWaitingForPlayers", 30),
        }
        if game_type in RACE_TYPES:
            # Ces options ne concernent que la session « course » (vérifié : qualification, libre,
            # warmup et les modes à durée fixe gardent les règles d'usine du jeu)
            game_config.update(race_rules(race))
            game_config.update(custom_penalties(race))
            # départ lancé : le lanceur l'envoie toujours, arrêté par défaut
            game_config["race_start_mode"] = (race.get("SelectedStartModeValue")
                                              if race.get("SelectedStartModeValue") in RACE_START_MODES
                                              else "Standing_Grid")
    elif game_type == FREEROAM_TYPE:
        fr = freeroam_settings(sessions.get("FreeroamSession", {}))
        spawns = _freeroam_spawns()
        game_config = {
            "freeroam_time_of_day":               _tod(fr),
            "freeroam_traffic_mode":              fr["SelectedTrafficModeValue"],
            "freeroam_traffic_quantity":          fr["SelectedTrafficQuantityValue"],
            "freeroam_enable_traffic_collisions": fr["EnableTrafficCollisions"],
            "freeroam_spawn_park":                freeroam_spawn_park(fr["SelectedSpawnValue"], spawns),
        }
        # absente du lanceur, toujours envoyée : sans elle, le serveur 0.10 ne tourne pas en Easy
        # (essai du 10/12 : pas de téléportation possible sans la clé)
        game_config["freeroam_experience"] = fr["Experience"]
    else:
        # Practice ou Qualify : session unique
        _prefix_map = {
            "GameModeType_PRACTICE": ("practice", "PracticeSession"),
            "GameModeType_QUALIFY":  ("qualify",  "QualifyingSession"),
        }
        prefix, sess_key = _prefix_map.get(game_type, ("practice", "PracticeSession"))
        sess = sessions.get(sess_key, {})
        game_config = {
            f"{prefix}_duration":                     sess.get("Length", 300),
            f"{prefix}_time_of_day":                  _tod(sess),
            f"{prefix}_overtime_waiting_next_session": sess.get("OvertimeWaitingNextSession", 10),
            f"{prefix}_max_wait_to_box":              sess.get("MaxWaitToBox", 10),
        }

    season_dict = {
        "game_type":        game_type,
        "event": {
            "track":        track,
            "layout":       layout,
            "event_name":   event_name,
            "track_length": str(track_length),
        },
        "export_json":      False,
        "game_config":      game_config,
        "weather_type":     event.get("SelectedWeatherTypeValue", "GameModeSelectionWeatherType_CLEAR"),
        "weather_behaviour": event.get("SelectedWeatherBehaviorValue", "GameModeSelectionWeatherBehaviour_STATIC"),
        "initial_grip":     event.get("SelectedInitialGripValue", "InitialGrip_GREEN"),
    }
    season_dict["asssist_preset"] = assist_preset(event)

    sc_b64 = encode_serverconfig(server_dict)
    sd_b64 = encode_seasondefinition(season_dict)
    return sc_b64, sd_b64
