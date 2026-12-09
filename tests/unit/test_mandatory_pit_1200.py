"""Arrêt obligatoire : comme le lanceur de Kunos, seulement en course au temps d'au moins 1200 s."""
from app.services.config_builder import race_rules


def test_mandatory_pit_needs_timed_race_of_20_minutes():
    base = {"MandatoryPitStop": True, "PitWindow": 600}
    assert race_rules(dict(base, Length=1200))["mandatory_pit_stop"] is True
    assert "mandatory_pit_stop" not in race_rules(dict(base, Length=1199))
    assert "mandatory_pit_stop" not in race_rules(dict(base, Length=3600, RaceByLaps=True, Laps=20))
