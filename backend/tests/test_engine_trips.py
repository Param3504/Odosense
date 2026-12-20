from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

from app.config import Settings
from app.engine.trips import check_trips, touched_days, trip_speed


def trip(id, start, end, km, source="platform"):
    return SimpleNamespace(id=id, started_at=start, ended_at=end, distance_km=km, source=source, vehicle_id=1)


def review(trip_id, status):
    return SimpleNamespace(gps_trip_id=trip_id, status=status)


FAST = trip(1, datetime(2026, 11, 2, 9), datetime(2026, 11, 2, 9, 20), 500)
SLOW = trip(2, datetime(2026, 11, 2, 10), datetime(2026, 11, 2, 22), 900)


def test_aa_a_fast_trip_is_undecided_and_left_out():
    used, results = check_trips([FAST, SLOW], Settings())
    assert [t.id for t in used] == [2]
    assert len(results) == 1 and results[0]["state"] == "undecided"
    assert results[0]["speed_kmh"] == 1500.0 and results[0]["day_figures"] is None


def test_aa4_speed_is_distance_over_duration_and_the_setting_decides():
    assert trip_speed(SLOW) == 75.0
    used, results = check_trips([SLOW], Settings())
    assert results == [] and used == [SLOW]
    used, results = check_trips([SLOW], replace(Settings(), trip_max_speed_kmh=60))
    assert used == [] and results[0]["state"] == "undecided"


def test_aa_a_trip_at_exactly_the_limit_is_not_implausible():
    exact = trip(3, datetime(2026, 11, 2, 9), datetime(2026, 11, 2, 10), 200)
    used, results = check_trips([exact], Settings())
    assert used == [exact] and results == []


def test_aa3_confirmed_is_used_and_excluded_is_left_out_and_neither_is_deleted():
    used, results = check_trips([FAST], Settings(), [review(1, "confirmed")])
    assert used == [FAST] and results[0]["state"] == "confirmed"
    used, results = check_trips([FAST], Settings(), [review(1, "excluded")])
    assert used == [] and results[0]["state"] == "excluded"
    assert FAST.distance_km == 500


def test_aa5_a_trip_over_midnight_touches_both_days():
    over = trip(4, datetime(2026, 11, 2, 23, 50), datetime(2026, 11, 3, 0, 10), 400)
    _, results = check_trips([over], Settings())
    assert [d.isoformat() for d in touched_days(results[0])] == ["2026-11-02", "2026-11-03"]


def test_aa7_the_rule_applies_to_each_source():
    other = trip(5, datetime(2026, 11, 2, 9), datetime(2026, 11, 2, 9, 20), 500, source="gps_box")
    used, results = check_trips([FAST, other], Settings())
    assert used == [] and {r["source"] for r in results} == {"platform", "gps_box"}
