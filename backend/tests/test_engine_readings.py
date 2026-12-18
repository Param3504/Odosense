from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

from app.config import Settings
from app.engine.distance import build_days, choose_series
from app.engine.energy import build_energy
from app.engine.readings import check_readings, mark_joined_days


def at(day, hour=12, month=11):
    return datetime(2026, month, day, hour)


def make_readings(figures, source="manual", first_day=1, start_id=1):
    return [
        SimpleNamespace(id=start_id + i, recorded_at=at(first_day + i), reading_km=km, source=source)
        for i, km in enumerate(figures)
    ]


def make_trips(per_day, first_day=2, source="platform"):
    return [
        SimpleNamespace(
            started_at=at(first_day + i, 8), ended_at=at(first_day + i, 9), distance_km=km, source=source
        )
        for i, km in enumerate(per_day)
    ]


def sources(coverage="all_movement"):
    return [SimpleNamespace(name="platform", coverage=coverage, priority=100)]


def vehicle(max_km=None):
    return SimpleNamespace(odometer_max_km=max_km, energy_type="petrol", baseline_efficiency=18, efficiency_unit="km/l", capacity_qty=None)


def check(figures, per_day, settings=None, events=(), coverage="all_movement", max_km=None, reviews=()):
    readings = make_readings(figures)
    used, results = check_readings(
        readings,
        make_trips(per_day),
        sources(coverage),
        list(events),
        vehicle(max_km),
        settings or Settings(),
        reviews,
    )
    return readings, used, results


def held_ids(results):
    return [r["odometer_reading_id"] for r in results if r["state"] == "held"]


def test_w1_digits_swapped_is_held_and_leaves_no_problem_day():
    readings, used, results = check([1000, 1020, 1200], [100, 100])
    assert held_ids(results) == [2]
    row = results[0]
    assert row["previous_km"] == 1000 and row["next_km"] == 1200 and row["used_km"] is None
    assert row["reading_km"] == 1020 and row["previous_gps_km"] == 100 and row["next_gps_km"] == 100
    assert row["first_error_km"] == -80 and row["second_error_km"] == 80
    assert [r.id for r in used] == [1, 3]
    days, _ = build_days(used, make_trips([100, 100]), sources(), [], [], vehicle(), Settings(), (None, None), series="manual")
    mark_joined_days(days, used, results, "manual")
    by_day = {r["day"].day: r for r in days}
    assert by_day[2]["reason"] == "reading_held" and by_day[3]["reason"] == "reading_held"
    assert {r["problem"] for r in days} == {"none"}


def test_w2_dropped_digit_is_held():
    readings, used, results = check([1000, 120, 1300], [200, 100])
    assert held_ids(results) == [2]
    days, _ = build_days(used, make_trips([200, 100]), sources(), [], [], vehicle(), Settings(), (None, None), series="manual")
    assert {r["problem"] for r in days} == {"none"}


def test_w3_a_reading_typed_twice_is_held_the_second_time():
    readings, used, results = check([1000, 1100, 1100, 1300], [100, 100, 100])
    assert held_ids(results) == [3]


def test_w4_a_real_gap_is_not_held_because_the_errors_share_a_sign():
    readings, used, results = check([1000, 1020, 1040], [100, 100])
    assert results == [] and used == readings


def test_w5_a_typo_beside_a_real_gap_is_not_held():
    readings, used, results = check([1000, 1020, 1300], [100, 100])
    assert results == [] and used == readings


def test_w6_two_wrong_readings_in_a_row_are_not_held():
    wide = replace(Settings(), tol_pct=0.30)
    readings, used, results = check([1000, 1070, 1230, 1300], [100, 100, 100], settings=wide)
    assert results == [] and used == readings


def test_w7_a_wrong_first_or_last_reading_is_not_held():
    _, used, results = check([900, 1100, 1200, 1300], [100, 100, 100])
    assert results == []
    _, used, results = check([1000, 1100, 1200, 1999], [100, 100, 100])
    assert results == []


def test_w8_a_wrap_explained_drop_or_a_reset_between_is_not_held():
    _, _, results = check([99950, 40, 140, 240], [100, 100, 100], max_km=100000)
    assert results == []
    reset = SimpleNamespace(kind="odometer_reset", effective_at=at(2, 18))
    _, _, results = check([1000, 1020, 1200], [100, 100], events=[reset])
    assert results == []
    tracker = SimpleNamespace(kind="tracker_swap", effective_at=at(2, 18))
    _, _, results = check([1000, 1020, 1200], [100, 100], events=[tracker])
    assert held_ids(results) == [2]


def test_w9_partial_coverage_or_no_trips_is_not_held():
    _, _, results = check([1000, 1020, 1200], [100, 100], coverage="paid_only")
    assert results == []
    _, _, results = check([1000, 1020, 1200], [100])
    assert results == []
    _, _, results = check([1000, 1020, 1200], [])
    assert results == []


def test_w10_reviews_never_hold_again_and_a_corrected_figure_replaces_the_typed_one():
    confirmed = SimpleNamespace(odometer_reading_id=2, status="confirmed", corrected_km=None)
    readings, used, results = check([1000, 1020, 1200], [100, 100], reviews=[confirmed])
    assert [r.reading_km for r in used] == [1000, 1020, 1200]
    assert results[0]["state"] == "confirmed" and results[0]["used_km"] == 1020
    corrected = SimpleNamespace(odometer_reading_id=2, status="corrected", corrected_km=1100)
    readings, used, results = check([1000, 1020, 1200], [100, 100], reviews=[corrected])
    assert [r.reading_km for r in used] == [1000, 1100, 1200]
    assert readings[1].reading_km == 1020
    assert results[0]["state"] == "corrected" and results[0]["used_km"] == 1100


def test_w12_a_held_reading_is_not_used_in_the_energy_walk():
    figures = [1000, 120, 1300, 1400, 1500]
    per_day = [200, 100, 100, 100]
    readings, used, results = check(figures, per_day)
    assert held_ids(results) == [2]
    events = [
        SimpleNamespace(id=1, occurred_at=at(1, 13), energy_type="petrol", is_full=True, measure_point=None, quantity=30, unit="litre", odometer_km=None),
        SimpleNamespace(id=2, occurred_at=at(4, 13), energy_type="petrol", is_full=True, measure_point=None, quantity=20, unit="litre", odometer_km=None),
    ]

    def windows(items):
        found, _, _ = build_energy(events, [], items, [], vehicle(), Settings(), None)
        return found

    assert windows(readings)[0]["reason"] == "odometer_problem"
    kept = windows(used)[0]
    assert kept["state"] != "not_assessable" and kept["distance_km"] is not None


def test_w13_the_series_does_not_change_with_a_hold():
    chip = make_readings([1000, 1020, 1200], source="chip", start_id=1)
    manual = make_readings([1000, 1100, 1200], source="manual", start_id=4)
    both = chip + manual
    assert choose_series(both) == "chip"
    used, results = check_readings(
        both, make_trips([100, 100]), sources(), [], vehicle(), Settings()
    )
    assert held_ids(results) == [2]
    assert choose_series(used) == "manual"
    days, _ = build_days(used, make_trips([100, 100]), sources(), [], [], vehicle(), Settings(), (None, None), series="chip")
    assert {r["odometer_source"] for r in days} == {"chip"}


def test_w14_the_same_input_gives_the_same_result_and_a_new_reading_can_hold_the_last_one():
    first = check([1000, 1100, 1020], [100, 100])
    again = check([1000, 1100, 1020], [100, 100])
    assert first[2] == again[2] == []
    _, _, results = check([1000, 1100, 1020, 1300], [100, 100, 100])
    assert held_ids(results) == [3]
    _, _, repeat = check([1000, 1100, 1020, 1300], [100, 100, 100])
    assert results == repeat
