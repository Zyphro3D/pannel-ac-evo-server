import json
import logging
import time
from flask import Blueprint, redirect, url_for, request, render_template
from flask_login import current_user
from app.models import LapArchive, LapRecord, SessionResult, TrackMeta
from app.services.database import db
from app.services.results_parser import lap_is_valid
from app.utils import superadmin_required
from app.services import audit
from app.services.server_config import load_cars, CAR_PROP_MAPS as _PROP_MAPS, CAR_CATEGORY_ORDER as _CAT_ORDER

log = logging.getLogger(__name__)

leaderboard_bp = Blueprint("leaderboard", __name__)

_circuits_cache: dict | None = None
_circuits_cache_at: float = 0.0
_CIRCUITS_TTL = 60.0


def invalidate_circuits_cache():
    global _circuits_cache, _circuits_cache_at
    _circuits_cache = None
    _circuits_cache_at = 0.0


def build_car_lookup() -> dict:
    try:
        cars = load_cars()
    except Exception:
        return {}
    lookup = {}
    for c in cars:
        key = c["display_name"].split(" - ")[0]
        if key not in lookup:
            lookup[key] = {
                "p1": _PROP_MAPS["property_1"].get(c.get("property_1"), ""),
                "pi": round(c.get("performance_indicator", 0), 1),
            }
    return lookup


def _fmt_ms(ms: int) -> str:
    minutes, rest = divmod(int(ms), 60000)
    return f"{minutes}:{rest // 1000:02d}.{rest % 1000:03d}"


def valid_lap_filter():
    """Équivalent SQL de results_parser.lap_is_valid (NULL = inconnu = exclu)."""
    return LapRecord.lap_flags.op("&")(2 | 1 | 128) == 2


def not_invalid_lap_filter():
    """Historique personnel : écarte les tours invalides, garde ceux d'avant les drapeaux (inconnus)."""
    return db.or_(LapRecord.lap_flags.is_(None), valid_lap_filter())


def _track_keys() -> dict:
    """track_value -> (circuit, tracé), la clé utilisée par les résultats de session."""
    return {tm.track_value: (tm.track_name, tm.layout) for tm in TrackMeta.query.all()}


def _live_laps():
    """Tours valides enregistrés en direct (récents puis archivés) : (steam_id, pseudo, voiture, circuit, ms, secteurs)."""
    rows = LapRecord.query.with_entities(
        LapRecord.steam_id, LapRecord.nickname, LapRecord.car, LapRecord.track_value, LapRecord.lap_time_ms,
        LapRecord.sector1_ms, LapRecord.sector2_ms, LapRecord.sector3_ms).filter(valid_lap_filter()).order_by(LapRecord.id)
    for sid, nick, car, track, ms, s1, s2, s3 in rows:
        yield sid, nick, car, track, ms, (s1, s2, s3)
    for arc in LapArchive.query.yield_per(100):
        for lap in json.loads(arc.laps_json):
            if not lap_is_valid(lap.get("f")):
                continue
            yield (arc.steam_id, arc.nickname, lap.get("car", ""), arc.track_value, lap.get("t", 0),
                   (lap.get("s1"), lap.get("s2"), lap.get("s3")))


def latest_laps(limit: int) -> list:
    """Derniers tours valides, tous serveurs confondus, du plus récent au plus ancien."""
    from app.services.kspkg_reader import get_car_name
    tracks = {tm.track_value: tm for tm in TrackMeta.query.all()}
    laps = []
    for lap in LapRecord.query.filter(valid_lap_filter()).order_by(LapRecord.recorded_at.desc(), LapRecord.id.desc()).limit(limit):
        tm = tracks.get(lap.track_value)
        parts = (lap.track_value or "").split("|")
        laps.append({
            "driver": lap.nickname or "?",
            "car": get_car_name(lap.car) if lap.car else "—",
            "track": tm.track_name if tm else parts[0] or "—",
            "layout": tm.layout if tm else (parts[1] if len(parts) > 1 else ""),
            "track_id": tm.id if tm else None,
            "time": _fmt_ms(lap.lap_time_ms),
            "recorded_at": lap.recorded_at,
        })
    return laps


def _collect_best_by_track() -> dict:
    """Meilleur temps par (track, layout, pilote, véhicule), tous circuits confondus (cache 60s).

    Deux sources : les résultats de fin de session et les tours enregistrés en direct. Un serveur
    en boucle (cycle) n'écrit jamais de résultat : sans les tours en direct, il n'aurait aucun classement."""
    global _circuits_cache, _circuits_cache_at
    if _circuits_cache is not None and (time.monotonic() - _circuits_cache_at) < _CIRCUITS_TTL:
        return _circuits_cache

    from app.services.results_parser import get_parsed

    car_lookup = build_car_lookup()
    best: dict[tuple, dict] = {}

    # Tous les résultats, lus par lots : l'ancien plafond de 2000 lignes (les plus anciennes) aurait
    # exclu les résultats récents dès le 2001e, donc figé les records.
    rows = SessionResult.query.order_by(SessionResult.received_at.asc()).yield_per(100)
    for r in rows:
        try:
            parsed = get_parsed(r)
        except Exception:
            continue

        track  = parsed.get("track", "")
        layout = parsed.get("layout", "")
        if not track.strip():
            continue

        is_race = parsed.get("is_race", False)

        for driver in parsed.get("standings", []):
            car_name = driver.get("car", "")
            if not car_name:
                continue

            if is_race:
                # Le tour le plus rapide d'une course peut être coupé : seul le meilleur tour valide compte
                valid   = [l for l in driver.get("all_laps", []) if l["time_ms"] > 0 and lap_is_valid(l["flags"])]
                lap     = min(valid, key=lambda l: l["time_ms"], default={})
                lap_ms  = lap.get("time_ms", 0)
                lap_str = lap.get("time", "")
                splits  = [s["time"] for s in lap.get("splits", [])]
            else:
                lap_ms  = driver.get("best_lap_ms", 0)
                lap_str = driver.get("best_lap", "")
                splits  = driver.get("best_splits", [])

            if not lap_ms or lap_ms <= 0:
                continue

            pilot = driver.get("player_id") or driver.get("nickname", "")
            key = (track, layout, pilot, car_name)
            if key not in best or lap_ms < best[key]["time_ms"]:
                info = car_lookup.get(car_name, {})
                best[key] = {
                    "time_ms": lap_ms,
                    "time":    lap_str,
                    "driver":  driver.get("nickname", ""),
                    "car":     car_name,
                    "p1":      info.get("p1", ""),
                    "pi":      info.get("pi", 0),
                    "splits":  splits,
                }

    from app.services.kspkg_reader import get_car_name
    track_keys = _track_keys()
    car_names: dict[str, str] = {}
    for sid, nick, car_slug, track_value, lap_ms, sectors in _live_laps():
        track_key = track_keys.get(track_value)
        if not track_key or not lap_ms or lap_ms <= 0:
            continue
        if car_slug not in car_names:
            car_names[car_slug] = get_car_name(car_slug) if car_slug else "—"
        car_name = car_names[car_slug]
        key = (*track_key, sid, car_name)
        if key not in best or lap_ms < best[key]["time_ms"]:
            info = car_lookup.get(car_name, {})
            best[key] = {
                "time_ms": lap_ms,
                "time":    _fmt_ms(lap_ms),
                "driver":  nick,
                "car":     car_name,
                "p1":      info.get("p1", ""),
                "pi":      info.get("pi", 0),
                "splits":  [_fmt_ms(s) if s else "—" for s in sectors],
            }

    by_track: dict[tuple, list] = {}
    shown = set()       # même tour vu par les deux sources, sous deux noms de voiture : une seule ligne
    for (track, layout, pilot, _car), entry in best.items():
        if (track, layout, pilot, entry["time_ms"]) in shown:
            continue
        shown.add((track, layout, pilot, entry["time_ms"]))
        by_track.setdefault((track, layout), []).append(entry)

    _circuits_cache = by_track
    _circuits_cache_at = time.monotonic()
    return by_track


def unverified_by_track() -> dict:
    """track_value -> meilleurs tours à la validité inconnue, un par pilote et par voiture, triés."""
    from app.services.kspkg_reader import get_car_name
    best: dict[tuple, LapRecord] = {}
    for lap in LapRecord.query.filter(LapRecord.lap_flags.is_(None)).order_by(LapRecord.lap_time_ms, LapRecord.id):
        best.setdefault((lap.track_value, lap.steam_id, lap.car), lap)
    out: dict[str, list] = {}
    for lap in best.values():
        out.setdefault(lap.track_value, []).append({
            "id": lap.id, "driver": lap.nickname, "car": get_car_name(lap.car) if lap.car else "—",
            "sectors": [_fmt_ms(s) if s else "—" for s in (lap.sector1_ms, lap.sector2_ms, lap.sector3_ms)], "time": _fmt_ms(lap.lap_time_ms),
            "time_ms": lap.lap_time_ms, "recorded_at": lap.recorded_at})
    return out


def build_circuit_overview() -> list:
    """Un élément par circuit actif (TrackMeta), avec ou sans résultat.

    Tri : circuits avec un temps enregistré d'abord (ordre alphabétique),
    puis circuits sans résultat (ordre alphabétique) — un circuit avec temps
    n'est jamais moins prioritaire qu'un circuit sans temps, peu importe le nom.
    """
    by_track = _collect_best_by_track()
    unverified = unverified_by_track()
    overview = []
    for tm in TrackMeta.query.filter_by(is_active=True).order_by(TrackMeta.track_name).all():
        entries = by_track.get((tm.track_name, tm.layout), [])
        best = min(entries, key=lambda e: e["time_ms"]) if entries else None
        overview.append({"track_meta": tm, "best": best, "total": len(entries),
                         "unverified": next(iter(unverified.get(tm.track_value, [])), None)})
    overview.sort(key=lambda c: (c["best"] is None, c["unverified"] is None, c["track_meta"].track_name))
    return overview


def get_circuit_entries(track_meta, car: str | None = None, category: str | None = None,
                         pi_min: float | None = None, pi_max: float | None = None):
    """Entrées filtrées pour un circuit + options de filtre disponibles (véhicules/catégories/PI)."""
    by_track = _collect_best_by_track()
    entries = list(by_track.get((track_meta.track_name, track_meta.layout), []))
    entries.sort(key=lambda e: e["time_ms"])

    cars_available = sorted({e["car"] for e in entries})
    cats_available = [c for c in _CAT_ORDER if any(e["p1"] == c for e in entries)]
    pis = [e["pi"] for e in entries if e["pi"]]
    filter_options = {
        "cars": cars_available,
        "categories": cats_available,
        "pi_bounds": (min(pis), max(pis)) if pis else (0, 0),
    }

    filtered = entries
    if car:
        filtered = [e for e in filtered if e["car"] == car]
    if category:
        filtered = [e for e in filtered if e["p1"] == category]
    if pi_min is not None:
        filtered = [e for e in filtered if e["pi"] >= pi_min]
    if pi_max is not None:
        filtered = [e for e in filtered if e["pi"] <= pi_max]

    return filtered, filter_options


@leaderboard_bp.route("/leaderboard")
def leaderboard():
    return redirect(url_for("public.results", v="leaderboard"))


@leaderboard_bp.route("/results/laps")
def laps_table():
    """Fragment rafraîchi par la page Résultats : derniers tours bouclés."""
    limit = min(max(request.args.get("n", 50, type=int), 1), 100)
    return render_template("_partials/latest_laps_table.html", laps=latest_laps(limit))


@leaderboard_bp.route("/results/circuit/<int:track_id>")
def circuit_detail(track_id):
    tm = db.get_or_404(TrackMeta, track_id)
    car      = request.args.get("car") or None
    category = request.args.get("cat") or None
    pi_min   = request.args.get("pi_min", type=float)
    pi_max   = request.args.get("pi_max", type=float)

    entries, filter_options = get_circuit_entries(tm, car, category, pi_min, pi_max)

    if request.headers.get("HX-Request"):
        return render_template("_partials/circuit_results_table.html", entries=entries)

    return render_template("circuit_detail.html", track=tm, entries=entries,
                           unverified=unverified_by_track().get(tm.track_value, []),
                           filter_options=filter_options,
                           car=car, category=category, pi_min=pi_min, pi_max=pi_max)


@leaderboard_bp.route("/results/laps/<int:lap_id>/validate", methods=["POST"])
@superadmin_required
def validate_lap(lap_id):
    """Le super-admin accepte un tour dont le jeu n'a pas transmis la validité. Jamais un tour invalide."""
    lap = db.get_or_404(LapRecord, lap_id)
    tm = TrackMeta.query.filter_by(track_value=lap.track_value).first_or_404()
    if lap.lap_flags is None:
        lap.lap_flags = 2
        db.session.commit()
        invalidate_circuits_cache()
        audit.record("lap.validate", target=f"{lap.nickname} {_fmt_ms(lap.lap_time_ms)}", detail={"lap_id": lap.id})
    return redirect(url_for("leaderboard.circuit_detail", track_id=tm.id))
