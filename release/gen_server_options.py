"""Catalogue des options de lancement du serveur AC EVO 0.10, depuis `AssettoCorsaEVOServer.exe -helpfull`.
Usage : wine AssettoCorsaEVOServer.exe -helpfull > helpfull.txt ; python release/gen_server_options.py helpfull.txt app/services/server_options.json
À relancer à chaque version du serveur (et revoir EXCLUS, GROUPES, PLAGES, FR)."""
import json, re, sys
src, out = sys.argv[1], sys.argv[2]
txt = open(src, encoding="utf-8", errors="replace").read().split("\n")
entries, mod, cur = [], None, None
for line in txt:
    m = re.match(r"\s+Flags from .*\\(.+?):$", line)
    if m:
        mod = m.group(1); continue
    if line.startswith("    -"):
        cur = {"mod": mod, "raw": line.strip()}; entries.append(cur)
    elif line.startswith("      ") and cur:
        cur["raw"] += " " + line.strip()
opts = []
for e in entries:
    m = re.match(r"-(\w+) \((.*)\) type: (\w+) default: (.*)$", e["raw"])
    if not m:
        print("illisible", e["raw"], file=sys.stderr); continue
    name, desc, typ, dflt = m.groups()
    dflt = dflt.strip().strip('"')
    opts.append({"name": name, "mod": e["mod"], "type": typ, "default": dflt, "en": desc.strip()})

EXCLUS = {"serverconfig", "seasondefinition", "configjson", "seasonjson", "embedded_serverconfig",
          "embedded_seasondefinition", "name", "no_lobby", "log_debug", "log_file", "url", "backend",
          "steam_id", "profile_id", "player_guid_prefix", "editor_modder", "dump_sha_tables"}
EXCLUS_MOD = {"gflags.cc", "gflags_completions.cc", "gflags_reporting.cc"}

GROUPES = [
 ("course", ["never_ending_sessions", "long_grid", "track_limit_safezone", "track_limit_safezone_pre_control_point",
             "enable_control_point_track_limits", "rolling_start_single_line_speed_kmh",
             "rolling_start_double_line_speed_kmh", "rolling_start_green_flag_speed_kmh", "rolling_start_test",
             "mandatory_pitstop_start_ms", "mandatory_pitstop_end_ms", "mandatory_pitstop_refuel",
             "mandatory_pitstop_tyrechange", "use_microsectors2", "dynamic_weather", "disable_dynamic_track"]),
 ("ia", ["virtual_ai_cars", "ai_stay_in_pits", "ai_as_controlpoint_obstacles", "ai_thread_interval_ms",
         "ai_version", "ai_experimental_feature", "ai_enable_evo_next", "simexpo_ai_skill_min",
         "simexpo_ai_skill_max", "simexpo_ai_expert_mode"]),
 ("trafic", ["force_remote_traffic", "disable_remote_traffic", "traffic", "gameplay_area", "free_roaming",
             "freeroam_fast_load"]),
 ("reseau", ["disable_content_validation", "disable_performance_validation", "physics_no_collision_skip",
             "netcar_physics_blend", "profile_cpu_on_request"]),
 ("journal", ["full_log_flush", "enable_log_history", "log_copypaste_mode", "log_off", "log_critical", "log_error",
              "log_warning", "log_info", "log_trace", "write_server_results", "testing_server_results",
              "testing_server_entrylist", "print_race_cut_logic", "dumplevel", "veh_crashdumps", "disable_lpp",
              "clear_guid"]),
 ("machine", ["ram_limit_mb", "simulatedcores", "minimumcores", "potato"]),
]
def groupe(o):
    n = o["name"]
    for g, noms in GROUPES:
        if n in noms: return g
    if n.startswith("traffic_"): return "trafic"
    if n.startswith("netcode_"): return "reseau"
    if o["mod"] == "AIGFlagsDeclarations.cpp": return "ia"
    return "dev"

# plages des curseurs (min, max, pas) — choisies d'après le défaut et le sens de l'option
PLAGES = {
 "virtual_ai_cars": (0, 32, 1), "ai_thread_interval_ms": (10, 1000, 10), "simexpo_ai_skill_min": (0, 100, 1),
 "simexpo_ai_skill_max": (0, 100, 1), "track_limit_safezone": (0, 2, 0.05),
 "track_limit_safezone_pre_control_point": (0, 20, 0.5),
 "rolling_start_single_line_speed_kmh": (0, 300, 5), "rolling_start_double_line_speed_kmh": (0, 300, 5),
 "rolling_start_green_flag_speed_kmh": (0, 300, 5),
 "traffic_max_total_cars": (0, 300, 5), "traffic_meters_per_car": (10, 300, 5), "traffic_min_local_cars": (0, 60, 1),
 "traffic_stress_cars": (0, 300, 5), "traffic_awareness_headway_s": (0.5, 5, 0.1), "traffic_follow_decel": (1, 15, 0.5),
 "traffic_lane_change_duration_s": (1, 10, 0.5), "traffic_lane_change_cooldown_s": (0, 60, 1),
 "traffic_lane_change_min_advantage_kmh": (0, 50, 1), "traffic_lane_clear_lateral_m": (0.5, 5, 0.1),
 "traffic_lane_change_no_intersection_m": (0, 100, 5), "traffic_lookahead_max_angle_deg": (5, 60, 1),
 "traffic_trajectory_horizon_m": (20, 300, 10), "traffic_vertical_separation": (1, 10, 0.5),
 "traffic_indicator_hold_s": (0, 10, 0.5), "traffic_debug_log_interval": (0.5, 30, 0.5),
 "traffic_test_speed_spread": (0, 0.5, 0.05), "netcar_physics_blend": (1, 50, 1),
 "netcode_proxy_body_magnetism": (0, 5, 0.1), "netcode_proxy_body_collision_magnetism": (0, 5, 0.1),
 "netcode_proxy_body_relief": (0, 5, 0.1), "ram_limit_mb": (0, 32768, 512), "simulatedcores": (0, 32, 1),
}
FR = {
 "never_ending_sessions": "Toutes les séances deviennent des séances chronométrées sans fin (serveur d'entraînement permanent).",
 "long_grid": "Inverse l'ordre de la deuxième file de la grille de départ (0 1 2 3… → 0 9 2 7…).",
 "track_limit_safezone": "Marge ajoutée aux limites de piste (mètres). Plus grand = plus tolérant.",
 "track_limit_safezone_pre_control_point": "Marge plus large là où des portes remplacent les limites de piste.",
 "enable_control_point_track_limits": "Limites de piste par points de contrôle, quand le circuit en définit.",
 "rolling_start_single_line_speed_kmh": "Départ lancé : vitesse en file simple (0 = valeur du jeu).",
 "rolling_start_double_line_speed_kmh": "Départ lancé : vitesse en file double (0 = valeur du jeu).",
 "rolling_start_green_flag_speed_kmh": "Départ lancé : vitesse au drapeau vert (0 = valeur du jeu).",
 "rolling_start_test": "Essai de départ lancé : FULL ou SHORT.",
 "mandatory_pitstop_start_ms": "Arrêt obligatoire : début de la fenêtre (ms).",
 "mandatory_pitstop_end_ms": "Arrêt obligatoire : fin de la fenêtre (ms).",
 "mandatory_pitstop_refuel": "Arrêt obligatoire : ravitaillement exigé.",
 "mandatory_pitstop_tyrechange": "Arrêt obligatoire : changement de pneus exigé.",
 "use_microsectors2": "Micro-secteurs alternatifs.",
 "dynamic_weather": "Force la météo dynamique.",
 "disable_dynamic_track": "Désactive l'évolution de la piste (adhérence qui monte).",
 "virtual_ai_cars": "Fait apparaître ce nombre de voitures IA virtuelles (serveurs seulement selon Kunos ; 0 = IA permises sans en créer).",
 "ai_stay_in_pits": "Toutes les IA restent au stand.",
 "ai_as_controlpoint_obstacles": "Place des IA arrêtées le long de la piste (obstacles).",
 "ai_thread_interval_ms": "Intervalle de calcul des IA et des prévisions de classement (ms).",
 "ai_version": "Version du code des IA (essais Kunos).",
 "ai_experimental_feature": "Fonction expérimentale des IA (essais Kunos).",
 "ai_enable_evo_next": "IA expérimentales de nouvelle génération.",
 "force_remote_traffic": "Trafic calculé par le serveur au lieu de chaque joueur (essai Kunos).",
 "disable_remote_traffic": "Désactive le trafic calculé par le serveur (essai Kunos).",
 "traffic": "Trafic visible pour ce client en mode balade.",
 "gameplay_area": "Replace le joueur qui sort de la zone de jeu (toujours actif hors version de développement).",
 "free_roaming": "Expérience freeroam attendue (option temporaire de Kunos).",
 "freeroam_fast_load": "Chargement rapide du freeroam, sans végétation (développement).",
 "traffic_max_total_cars": "Plafond total de voitures de trafic.",
 "traffic_meters_per_car": "Mètres de route par voiture : plus petit = trafic plus dense.",
 "traffic_min_local_cars": "Nombre minimum de voitures de trafic autour d'un joueur.",
 "traffic_spawn_boost": "Remplit tout de suite la zone d'un joueur qui arrive.",
 "traffic_lane_changes": "Les voitures de trafic doublent en changeant de voie.",
 "traffic_rage": "Les voitures bloquées trop longtemps s'énervent (appels de phares, klaxon).",
 "traffic_right_of_way": "Priorités géométriques aux croisements.",
 "traffic_stress_cars": "ESSAI : nombre de voitures de trafic imposé, sans plafond (0 = arrêt).",
 "traffic_test_speed_spread": "ESSAI : écart de vitesse entre voitures de trafic (0,3 = 70 % à 130 %).",
 "disable_content_validation": "Désactive la vérification du contenu des joueurs à la connexion.",
 "disable_performance_validation": "Désactive la vérification des performances à la connexion.",
 "physics_no_collision_skip": "Trois fois plus de tests de collision : contacts plus fiables, plus de calcul.",
 "netcar_physics_blend": "Vitesse de lissage des voitures des autres joueurs.",
 "profile_cpu_on_request": "Mesure du processeur à la demande d'un client (outil Kunos).",
 "full_log_flush": "Écrit le journal du serveur à chaque image : rien de perdu en cas de plantage.",
 "enable_log_history": "Garde l'historique du journal.",
 "log_copypaste_mode": "Journal sans la date, pour comparer facilement.",
 "log_off": "Catégories de journal coupées (liste séparée par des virgules).",
 "log_critical": "Catégories de journal au niveau CRITIQUE.",
 "log_error": "Catégories de journal au niveau ERREUR.",
 "log_warning": "Catégories de journal au niveau AVERTISSEMENT.",
 "log_info": "Catégories de journal au niveau INFO.",
 "log_trace": "Catégories de journal au niveau le plus détaillé (TRACE).",
 "write_server_results": "Écrit les résultats du serveur.",
 "testing_server_results": "Résultats de test du serveur (outil Kunos).",
 "testing_server_entrylist": "Liste d'engagés de test (outil Kunos).",
 "print_race_cut_logic": "Affiche le détail des coupes de piste dans le journal.",
 "dumplevel": "Niveau de détail des rapports de plantage.",
 "veh_crashdumps": "Rapport de plantage à chaque exception.",
 "ram_limit_mb": "Limite la mémoire du serveur (Mo, 0 = sans limite).",
 "simulatedcores": "Limite le serveur à ce nombre de cœurs (0 = tous).",
 "minimumcores": "Utilise seulement le nombre minimum de cœurs.",
 "potato": "Simule un petit PC (8 cœurs, mémoire limitée).",
}
cat = []
for o in opts:
    if o["name"] in EXCLUS or o["mod"] in EXCLUS_MOD:
        continue
    d = {"name": o["name"], "group": groupe(o), "type": o["type"], "default": o["default"], "en": o["en"] or o["name"]}
    if o["name"] in FR: d["fr"] = FR[o["name"]]
    if o["type"] == "bool": d["ui"] = "bool"
    elif o["name"] in PLAGES:
        d["ui"] = "slider"; d["min"], d["max"], d["step"] = PLAGES[o["name"]]
    elif o["type"] in ("int32", "int64", "uint32", "uint64", "double"): d["ui"] = "number"
    else: d["ui"] = "text"
    cat.append(d)
ordre = [g for g, _ in GROUPES] ; ordre.insert(3, "trafic") if "trafic" not in ordre else None
ordre = ["course", "ia", "trafic", "reseau", "journal", "machine", "dev"]
cat.sort(key=lambda d: (ordre.index(d["group"]), d["name"]))
json.dump({"server_version": "0.10 (27201407)", "source": "AssettoCorsaEVOServer.exe -helpfull",
           "groups": ordre, "options": cat}, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
from collections import Counter
print(len(cat), Counter(d["group"] for d in cat), Counter(d["ui"] for d in cat))
