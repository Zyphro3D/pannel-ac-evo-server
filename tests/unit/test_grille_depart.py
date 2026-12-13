"""Place de départ : le jeu numérote la grille à partir de 0, et met aussi 0 aux pilotes qui n'y étaient pas."""
from app.services.championship import round_scores
from app.services.results_parser import parse_result_file


def _course(grille, sans_tour=()):
    g = lambda n: {"a": str(n + 1), "b": "9"}
    n = range(len(grille))
    return {
        "session_type": "Race", "track_name": "Monza",
        "drivers": [{"guid": g(i), "nickname": f"P{i}", "first_name": "", "last_name": "",
                     "player_id": f"7656119900000000{i}"} for i in n],
        "cars": [{"car_id": g(100 + i), "model_displayname": "Voiture", "race_number": i} for i in n],
        "car_standings": [{"car_id": g(100 + i), "starting_position": p} for i, p in enumerate(grille)],
        "driver_standings": [g(i) for i in n], "time_standings": [100000 + i for i in n],
        "laps": [{"car_key": g(100 + i), "driver_key": g(i), "time": 90000 + i, "split": [30000] * 3, "flags": 2}
                 for i in n if i not in sans_tour],
    }


def _places(data):
    return [d["starting_position"] for d in parse_result_file(data)["standings"]]


def test_la_pole_est_la_premiere_place():
    assert _places(_course([0, 2, 1])) == [1, 3, 2]


def test_un_pilote_sans_tour_hors_grille_n_est_pas_en_pole():
    assert _places(_course([0, 1, 0], sans_tour=(2,))) == [1, 2, 0]


def test_pole_inconnue_si_plusieurs_candidats():
    assert _places(_course([0, 1, 0])) == [0, 2, 0]


def test_bonus_de_pole_au_pilote_en_pole():
    parsed = parse_result_file(_course([1, 0, 2]))
    assert [pid[-1] for pid, s in round_scores(parsed, [10, 8, 6], 0, 1).items() if s["pole"]] == ["1"]


def test_pas_de_bonus_de_pole_si_la_pole_est_inconnue():
    parsed = parse_result_file(_course([0, 1, 0]))
    assert not [p for p, s in round_scores(parsed, [10, 8, 6], 0, 1).items() if s["pole"]]
