import json
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.models import (
    DailyReconciliation,
    EnergyWindow,
    Flag,
    GpsTrip,
    OdometerReading,
    Owner,
    ReconciliationInterval,
    Vehicle,
    VehicleEvent,
)
from test_energy import add_event
from test_flagging import add_pattern
from test_ratio import api_car, noisy
from test_report import NOW, build, report
from test_tier import drip, seed
from shownless import plain
from test_upload import auth, make_owner


def summary(client, auth, **params):
    response = client.get("/fleet/summary", params=params, headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def two_fills(first=1, second=5, qty=22.0):
    def extra(session, owner, car):
        add_event(session, owner, car, datetime(2026, 11, first, 20), 30, odo=1000 + 100 * first)
        add_event(session, owner, car, datetime(2026, 11, second, 20), qty, odo=1000 + 100 * second)

    return extra


def typed_fills(kind, unit, efficiency, efficiency_unit, qty, point=None):
    def extra(session, owner, car):
        car.energy_type = kind
        car.baseline_efficiency = efficiency
        car.efficiency_unit = efficiency_unit
        add_event(session, owner, car, datetime(2026, 11, 1, 20), 30, odo=1100, etype=kind, unit=unit)
        add_event(session, owner, car, datetime(2026, 11, 5, 20), qty, odo=1500, etype=kind, unit=unit)

    return extra


def rows_of(client, car_id):
    with client.session_factory() as s:
        return list(s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == car_id)))


def test_ad1_a_clean_car_shows_the_sums_of_its_stored_rows(client, auth):
    ids = build(client, [("OOOOOOO", two_fills())])
    body = summary(client, auth)
    car = body["cars"][0]
    rows = [r for r in rows_of(client, ids[0]) if body["start"] <= r.day.isoformat() <= body["end"]]
    assert car["distance"]["gps_km"] == pytest.approx(sum(r.gps_km for r in rows if r.interval_id is None), abs=0.01)
    assert car["distance"]["odometer_km"] == pytest.approx(sum(r.odo_km or 0 for r in rows if r.interval_id is None), abs=0.01)
    assert car["distance"]["unexplained_km"] == pytest.approx(
        sum(r.unexplained_km or 0 for r in rows if r.interval_id is None), abs=0.01
    )
    with client.session_factory() as s:
        windows = [w for w in s.scalars(select(EnergyWindow)) if w.closed_at is not None]
    entry = car["energy"][0]
    assert entry["unit"] == "litre" and entry["energy_type"] == "petrol"
    assert entry["used_qty"] == pytest.approx(sum(w.used_qty for w in windows), abs=0.01)
    assert entry["expected_qty"] == pytest.approx(sum(w.expected_qty for w in windows if w.expected_qty is not None), abs=0.01)
    assert entry["gap_qty"] == pytest.approx(sum(w.gap_qty or 0 for w in windows), abs=0.01)
    assert entry["windows_judged"] + entry["windows_not_judged"] == len(windows) and entry["windows_judged"] == 1
    assert car["flags"] == {"flag": 0, "watch": 0, "held": 0}
    assert body["totals"]["gps_km"] == car["distance"]["gps_km"]


def test_ad2_energy_entries_are_per_unit_and_never_added_across_types(client, auth):
    build(
        client,
        [
            ("OOOOOO", typed_fills("petrol", "litre", 18, "km/l", 22.0)),
            ("OOOOOO", typed_fills("cng", "kg", 20, "km/kg", 20.0)),
            ("OOOOOO", typed_fills("ev", "kWh", 6, "km/kWh", 70.0)),
        ],
    )
    body = summary(client, auth)
    units = {(e["energy_type"], e["unit"]) for c in body["cars"] for e in c["energy"]}
    assert units == {("petrol", "litre"), ("cng", "kg"), ("ev", "kWh")}
    totals = {(e["energy_type"], e["unit"]): e for e in body["totals"]["energy"]}
    assert set(totals) == units
    assert len(body["totals"]["energy"]) == 3
    assert body["totals"]["cars"] == 3
    assert body["totals"]["gps_km"] == pytest.approx(sum(c["distance"]["gps_km"] for c in body["cars"]), abs=0.01)
    assert body["totals"]["odometer_km"] == pytest.approx(sum(c["distance"]["odometer_km"] for c in body["cars"]), abs=0.01)


def test_ad2_ev_wall_and_battery_are_separate_entries(client, auth):
    from app.models import Owner

    build(client, [("OOOOOO", typed_fills("ev", "kWh", 6, "km/kWh", 70.0))])
    with client.session_factory() as s:
        windows = list(s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None))))
        assert windows
        clone = windows[0]
        s.add(
            EnergyWindow(
                owner_id=clone.owner_id,
                vehicle_id=clone.vehicle_id,
                energy_type="ev",
                unit="kWh",
                measure_point="battery",
                opened_at=clone.opened_at,
                closed_at=clone.closed_at,
                open_basis=clone.open_basis,
                open_day=clone.open_day,
                close_day=clone.close_day,
                used_qty=10.0,
                efficiency_unit=clone.efficiency_unit,
                state="no_distance",
            )
        )
        s.commit()
    body = summary(client, auth)
    points = sorted(str(e["measure_point"]) for e in body["cars"][0]["energy"])
    assert len(points) == 2 and "battery" in points
    assert len(body["totals"]["energy"]) == 2


def test_ad3_day_states_add_up_and_the_caveat_uses_its_own_numbers(client, auth):
    ids = build(client, ["OOOOOOO", "OO"])
    body = summary(client, auth)
    days = next(c for c in body["cars"] if c["vehicle_id"] == ids[1])["days"]
    assert sum(days["by_state"].values()) == days["with_rows"]
    assert days["with_rows"] + days["no_row"] == body["days_in_period"]
    assert days["by_state"]["no_data"] >= 1
    assert days["not_judged"] == days["with_rows"] - days["by_state"]["ok"] - days["by_state"]["gap"]
    assert days["caveat"] == (
        f"{days['not_judged']} of {days['with_rows']} days were not judged for distance; "
        "they are not counted as ok."
    )


def test_ad4_an_interval_ending_in_the_period_is_counted_whole_once(client, auth):
    ids = build(client, [("OONOO", None), ("OOOOO", None)])
    body = summary(client, auth)
    gappy = next(c for c in body["cars"] if c["vehicle_id"] == ids[0])
    clean = next(c for c in body["cars"] if c["vehicle_id"] == ids[1])
    assert len(gappy["intervals"]) == 1
    interval = gappy["intervals"][0]
    assert interval["start_day"] == "2026-11-03" and interval["end_day"] == "2026-11-04"
    with client.session_factory() as s:
        stored = s.scalars(select(ReconciliationInterval).where(ReconciliationInterval.vehicle_id == ids[0])).one()
        trips = s.scalar(select(func.sum(GpsTrip.distance_km)).where(GpsTrip.vehicle_id == ids[0]))
    assert interval["gps_km"] == stored.gps_km
    assert gappy["distance"]["gps_km"] == pytest.approx(trips, abs=0.01)
    assert clean["distance"]["gps_km"] == pytest.approx(500.0, abs=0.01)
    assert gappy["intervals_outside"] == 0


def test_ad4_an_interval_ending_after_the_period_is_outside_and_not_in_distance(client, auth):
    ids = build(client, [("OONOO", None)])
    body = summary(client, auth, start="2026-10-28", end="2026-11-03")
    car = body["cars"][0]
    assert car["intervals_outside"] == 1 and car["intervals"] == []
    with client.session_factory() as s:
        inside = [
            r
            for r in s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == ids[0]))
            if r.day <= date(2026, 11, 3) and r.interval_id is None
        ]
    assert car["distance"]["gps_km"] == pytest.approx(sum(r.gps_km for r in inside), abs=0.01)
    assert car["days"]["by_state"]["interval"] == 1


def test_ad5_a_window_opened_before_the_period_is_whole_and_open_windows_are_apart(client, auth):
    def fills(session, owner, car):
        add_event(session, owner, car, datetime(2026, 11, 1, 20), 30, odo=1100)
        add_event(session, owner, car, datetime(2026, 11, 5, 20), 22, odo=1500)
        add_event(session, owner, car, datetime(2026, 11, 6, 20), 5, full=False, odo=1600)

    build(client, [("OOOOOOO", fills)])
    body = summary(client, auth, start="2026-11-04", end="2026-11-07")
    car = body["cars"][0]
    window = car["windows"][0]
    assert window["opened_at"].startswith("2026-11-01") and window["closed_at"].startswith("2026-11-05")
    assert window["used_qty"] == 22.0
    assert car["energy"][0]["used_qty"] == 22.0
    assert car["open_windows"] and car["open_windows"][0]["used_qty_so_far"] == 5.0
    assert all(w["id"] != car["open_windows"][0].get("id") for w in car["windows"])
    assert car["energy"][0]["windows_judged"] == 1


def test_ad5_a_window_with_no_expected_figure_is_counted_as_not_judged(client, auth):
    build(client, [("OOOOOO", two_fills(second=5, qty=22.0))])
    body = summary(client, auth)
    entry = body["cars"][0]["energy"][0]
    assert entry["windows_judged"] + entry["windows_not_judged"] == 1 and entry["windows_judged"] == 1
    with client.session_factory() as s:
        window = s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None))).one()
        window.expected_qty = None
        window.gap_qty = None
        s.commit()
    entry = summary(client, auth)["cars"][0]["energy"][0]
    assert entry["windows_not_judged"] == 1 and entry["windows_judged"] == 0
    assert entry["not_judged_qty"] == 22.0 and entry["used_qty"] is None and entry["expected_qty"] is None


def test_ad6_freshness_and_lag_are_present_and_a_dead_feed_says_so(client, auth):
    build(client, ["OOO"])
    body = summary(client, auth)
    assert body["freshness"]["stale"] is True
    assert body["freshness"]["message"]
    assert "lagging" in body["report_lag"]
    assert body["freshness"] == report(client, auth)["headline"]["freshness"]
    assert body["report_lag"] == report(client, auth)["headline"]["report_lag"]


def test_ad7_a_retired_car_is_listed_with_its_date_and_one_retired_before_start_is_not(client, auth):
    ids = build(client, ["OOOOO", "OOOOO"])
    done = client.post(f"/vehicles/{ids[0]}/retire", json={"retired_on": "2026-11-04"}, headers=auth)
    assert done.status_code in (200, 201)
    body = summary(client, auth, start="2026-11-01", end="2026-11-05")
    retired = next(c for c in body["cars"] if c["vehicle_id"] == ids[0])
    assert retired["retired_on"] == "2026-11-04"
    later = summary(client, auth, start="2026-11-05", end="2026-11-05")
    assert [c["vehicle_id"] for c in later["cars"]] == [ids[1]]


def test_ad8_periods_and_their_errors(client, auth):
    build(client, ["OOOOOOOO"])
    week = summary(client, auth)
    assert week["period"] == "week" and week["days_in_period"] == 7
    assert week["end"] == report(client, auth)["week_end"] and week["start"] == report(client, auth)["week_start"]
    month = summary(client, auth, period="month")
    assert month["period"] == "month" and month["days_in_period"] == 30
    assert date.fromisoformat(month["end"]) - date.fromisoformat(month["start"]) == timedelta(days=29)
    rng = summary(client, auth, start="2026-11-02", end="2026-11-04")
    assert rng["period"] == "range" and rng["days_in_period"] == 3
    for params in (
        {"start": "2026-11-05", "end": "2026-11-01"},
        {"start": "2025-01-01", "end": "2026-11-01"},
        {"period": "year"},
        {"period": "week", "start": "2026-11-01", "end": "2026-11-03"},
        {"start": "2026-11-01"},
    ):
        assert client.get("/fleet/summary", params=params, headers=auth).status_code == 422
    assert summary(client, auth, start="2025-11-02", end="2026-11-02")["days_in_period"] == 366


def test_ad9_a_read_writes_nothing_has_no_driver_and_owners_are_separate(client, auth):
    build(client, [("OOOOOOO", two_fills())])
    other = make_owner(client, "B Cabs", "token-b")
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (DailyReconciliation, EnergyWindow, Flag, Vehicle)]
    body = summary(client, auth)
    with client.session_factory() as s:
        after = [s.scalar(select(func.count()).select_from(t)) for t in (DailyReconciliation, EnergyWindow, Flag, Vehicle)]
    assert before == after
    assert "driver" not in json.dumps(body).lower()
    mine = summary(client, other)
    assert mine["cars"] == [] and mine["totals"]["cars"] == 0
    assert client.get("/fleet/summary").status_code == 401


def test_ad_an_empty_owner_gets_an_empty_summary(client, auth):
    body = summary(client, auth)
    assert body["start"] is None and body["cars"] == [] and body["days_in_period"] == 0


def test_ad_flag_counts_and_day_counts_for_notes(client, auth):
    ids = build(client, ["OOO", "GGGGGG"])
    body = summary(client, auth)
    gap = next(c for c in body["cars"] if c["vehicle_id"] == ids[1])
    assert gap["flags"]["flag"] >= 1
    assert gap["distance"]["unexplained_km"] > 0
    assert gap["days"]["by_state"]["gap"] >= 3


def readings_then_trips_only(session, owner, car):
    for day in range(4, 8):
        start = datetime(2026, 11, day, 8)
        session.add(
            GpsTrip(
                owner_id=owner.id, vehicle_id=car.id, started_at=start,
                ended_at=start + timedelta(hours=1), distance_km=100, source="platform",
            )
        )
    later = datetime(2026, 11, 3, 14)
    session.add(
        GpsTrip(
            owner_id=owner.id, vehicle_id=car.id, started_at=later,
            ended_at=later + timedelta(hours=1), distance_km=50, source="platform",
        )
    )


def test_af1_gps_without_a_reading_is_apart_and_not_beside_the_odometer(client, auth):
    build(client, [("OOO", readings_then_trips_only)])
    body = summary(client, auth)
    assert body["end"] == "2026-11-07"
    distance = body["cars"][0]["distance"]
    assert distance["compared_days"] == 3
    assert distance["gps_km"] == 300.0 and distance["odometer_km"] == 300.0
    assert distance["not_compared"]["gps_km"] == 450.0
    assert distance["not_compared"]["days"] == 5
    assert plain(distance["not_compared"]["reasons"]) == [{"why": "no_reading", "days": 5, "gps_km": 450.0}]
    assert body["totals"]["not_compared"]["gps_km"] == 450.0 and body["totals"]["gps_km"] == 300.0


def test_af4_energy_figures_come_from_judged_windows_only(client, auth):
    def fills(session, owner, car):
        add_event(session, owner, car, datetime(2026, 11, 1, 20), 30, odo=1100)
        add_event(session, owner, car, datetime(2026, 11, 3, 20), 22, odo=1300)
        add_event(session, owner, car, datetime(2026, 11, 5, 20), 40, odo=1500)

    build(client, [("OOOOOO", fills)])
    with client.session_factory() as s:
        windows = list(s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None)).order_by(EnergyWindow.id)))
        assert len(windows) == 2
        judged, other = windows
        judged.state, judged.netted_with_id = "ok", None
        other.state, other.reason, other.netted_with_id = "not_assessable", "no_reading_near", None
        other.expected_qty = other.gap_qty = None
        s.commit()
        figures = (judged.used_qty, judged.expected_qty, judged.gap_qty, other.used_qty)
    body = summary(client, auth)
    for entry in (body["cars"][0]["energy"][0], body["totals"]["energy"][0]):
        assert entry["used_qty"] == pytest.approx(figures[0], abs=0.01) and entry["expected_qty"] == pytest.approx(figures[1], abs=0.01)
        assert entry["gap_qty"] == pytest.approx(figures[2], abs=0.01)
        assert entry["windows_judged"] == 1 and entry["windows_not_judged"] == 1
        assert entry["not_judged_qty"] == pytest.approx(figures[3], abs=0.01)
        assert entry["not_judged"] == [{"why": "no_reading_near", "windows": 1, "qty": figures[3]}]
    with client.session_factory() as s:
        for w in s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None))):
            w.state, w.reason, w.expected_qty, w.gap_qty = "not_assessable", "no_reading_near", None, None
        s.commit()
    body = summary(client, auth)
    for entry in (body["cars"][0]["energy"][0], body["totals"]["energy"][0]):
        assert entry["used_qty"] is None and entry["expected_qty"] is None and entry["gap_qty"] is None


def test_af4_an_open_window_only_gives_an_entry_with_null_figures(client, auth):
    def fills(session, owner, car):
        add_event(session, owner, car, datetime(2026, 11, 2, 20), 30, odo=1200)

    build(client, [("OOOO", fills)])
    body = summary(client, auth)
    for entry in (body["cars"][0]["energy"][0], body["totals"]["energy"][0]):
        assert entry["used_qty"] is None and entry["expected_qty"] is None and entry["gap_qty"] is None
        assert entry["windows_judged"] == 0


def thirty_days(gap_gps, letters="G" * 30):
    def extra(session, owner, car):
        add_pattern(session, owner, car, letters, gap_gps=gap_gps, baseline=False)

    return extra


def test_af6_an_honest_car_has_no_km_on_gap_days(client, auth):
    build(client, [("", thirty_days(96.0))])
    distance = summary(client, auth, period="month")["cars"][0]["distance"]
    days = summary(client, auth, period="month")["cars"][0]["days"]
    assert distance["split"]["on_gap_days"]["km"] == 0
    assert distance["split"]["within_tolerance"]["km"] == 120.0
    assert distance["unexplained_km"] == 120.0
    assert days["by_state"]["ok"] == 30


def split_total(distance):
    return sum(part["km"] for part in distance["split"].values())


def test_af6_the_parts_add_to_the_unexplained_km_for_days_and_intervals(client, auth):
    build(client, ["OOGGGOO", "OONOOGG"])
    body = summary(client, auth)
    for car in body["cars"]:
        distance = car["distance"]
        assert split_total(distance) == pytest.approx(distance["unexplained_km"], abs=0.01)
    assert plain(body["cars"][0]["distance"]["split"]["on_gap_days"]) == {
        "days": 3, "km": 36.0, "settling_days": 0, "fleet_held_days": 0,
    }
    assert split_total(body["totals"]) == pytest.approx(body["totals"]["unexplained_km"], abs=0.01)


def add_readings(session, owner, car, readings):
    for day, km in readings:
        session.add(
            OdometerReading(
                owner_id=owner.id, vehicle_id=car.id, recorded_at=datetime(2026, 11, day, 12), reading_km=km
            )
        )


def add_trip(session, owner, car, start, km, minutes=60):
    session.add(
        GpsTrip(
            owner_id=owner.id, vehicle_id=car.id, started_at=start,
            ended_at=start + timedelta(minutes=minutes), distance_km=km, source="platform",
        )
    )


def mixed_days(session, owner, car):
    add_readings(
        session, owner, car,
        [(2, 1100), (3, 1200), (4, 900), (5, 1000), (6, 1000), (7, 1100), (8, 50), (9, 150), (10, 250)],
    )
    for day in range(2, 11):
        add_trip(session, owner, car, datetime(2026, 11, day, 8), 100)
    add_trip(session, owner, car, datetime(2026, 11, 10, 9, 30), 500, minutes=10)
    session.add(
        VehicleEvent(
            owner_id=owner.id, vehicle_id=car.id, kind="odometer_reset", effective_at=datetime(2026, 11, 7, 18)
        )
    )


def test_af2_each_uncomparable_day_is_apart_under_its_own_reason(client, auth):
    build(client, [("", mixed_days)], start=date(2026, 11, 2))
    body = summary(client, auth, start="2026-11-01", end="2026-11-10")
    distance = body["cars"][0]["distance"]
    found = {r["why"]: (r["days"], r["gps_km"]) for r in distance["not_compared"]["reasons"]}
    assert found == {
        "odometer_went_back": (1, 100.0),
        "odometer_did_not_move": (1, 100.0),
        "odometer_reset": (1, 100.0),
        "trip_waiting": (1, 100.0),
    }
    assert distance["compared_days"] == 5
    assert distance["gps_km"] == 500.0 and distance["odometer_km"] == 500.0
    assert distance["gps_km"] + distance["not_compared"]["gps_km"] == pytest.approx(900.0, abs=0.01)


def test_af3_an_interval_ending_after_the_period_keeps_its_days_apart(client, auth):
    def middle(session, owner, car):
        add_trip(session, owner, car, datetime(2026, 11, 3, 8), 100)

    build(client, [("OONOO", middle)])
    distance = summary(client, auth, start="2026-11-01", end="2026-11-03")["cars"][0]["distance"]
    assert plain(distance["not_compared"]["reasons"]) == [{"why": "reading_after_period", "days": 1, "gps_km": 100.0}]
    assert distance["gps_km"] == 200.0 and distance["compared_days"] == 2
    whole = summary(client, auth, start="2026-11-01", end="2026-11-04")["cars"][0]["distance"]
    assert whole["not_compared"]["gps_km"] == 0 and whole["compared_days"] == 4
    assert whole["gps_km"] == 400.0 and whole["odometer_km"] == 400.0


def netted_pair(client):
    def fills(session, owner, car):
        add_event(session, owner, car, datetime(2026, 11, 1, 20), 30, odo=1100)
        add_event(session, owner, car, datetime(2026, 11, 3, 20), 22, odo=1300)
        add_event(session, owner, car, datetime(2026, 11, 5, 20), 40, odo=1500)

    build(client, [("OOOOOO", fills)])
    with client.session_factory() as s:
        first, second = s.scalars(
            select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None)).order_by(EnergyWindow.id)
        )
        for w, other, gap in ((first, second, 5.0), (second, first, -4.0)):
            w.state, w.netted_with_id, w.gap_qty, w.expected_qty, w.reason = "netted", other.id, gap, 11.0, None
        s.commit()


def test_af5_a_netted_pair_is_judged_only_with_its_partner_in_the_period(client, auth):
    netted_pair(client)
    both = summary(client, auth, start="2026-11-01", end="2026-11-06")["cars"][0]["energy"][0]
    assert both["windows_judged"] == 2 and both["gap_qty"] == 1.0 and both["gap_unconfirmed_qty"] == 0
    one = summary(client, auth, start="2026-11-04", end="2026-11-06")["cars"][0]["energy"][0]
    assert one["windows_judged"] == 0 and one["gap_qty"] is None
    assert [r["why"] for r in one["not_judged"]] == ["netted_partner_outside"]


def test_af5_an_uncertain_positive_gap_is_shown_as_unconfirmed(client, auth):
    netted_pair(client)
    with client.session_factory() as s:
        first, second = s.scalars(
            select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None)).order_by(EnergyWindow.id)
        )
        first.state, first.netted_with_id, first.gap_qty = "uncertain", None, 3.0
        second.state, second.netted_with_id, second.gap_qty = "uncertain", None, -2.0
        s.commit()
    entry = summary(client, auth)["cars"][0]["energy"][0]
    assert entry["gap_qty"] == 1.0 and entry["gap_unconfirmed_qty"] == 3.0


def test_af7_a_paid_only_car_says_empty_running_and_learning_days(client, auth):
    settings = replace(Settings(), calibration_days=7, baseline_lag_days=0)
    build(client, ["O" * 10], coverage="paid_only", settings=settings)
    distance = summary(client, auth, period="month")["cars"][0]["distance"]
    assert distance["includes_empty_running"] is True
    assert distance["split"]["learning"]["days"] > 0
    assert split_total(distance) == pytest.approx(distance["unexplained_km"], abs=0.01)


def test_af7_a_confirmed_ratio_says_how_many_km_it_covers(client, auth):
    car_id = api_car(client, noisy(27))
    before = summary(client, auth, period="month")["cars"][0]["distance"]
    assert before["ratio_covered_km"] is None and before["includes_empty_running"] is False
    assert client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth).status_code == 200
    body = summary(client, auth, period="month")
    with client.session_factory() as s:
        covered = [
            r.unexplained_km - r.excess_km
            for r in s.scalars(select(DailyReconciliation))
            if r.steady_ratio is not None and body["start"] <= r.day.isoformat() <= body["end"]
        ]
    assert covered
    assert body["cars"][0]["distance"]["ratio_covered_km"] == pytest.approx(sum(covered), abs=0.01)


def test_af7_a_watch_row_is_listed_with_its_running_km(client, auth):
    assert client.put("/settings", json={"steady_ratio_days": 60}, headers=auth).status_code == 200
    seed(client, drip(10))
    car = summary(client, auth, period="month")["cars"][0]
    assert len(car["watch"]) == 1
    assert car["watch"][0]["kind"] == "distance_cumulative" and car["watch"][0]["running_km"] > 0


def test_af8_interval_days_are_judged_as_part_of_a_reading(client, auth):
    build(client, ["OONOOO"])
    days = summary(client, auth, start="2026-11-01", end="2026-11-06")["cars"][0]["days"]
    assert days["judged_in_interval"] == 2 and days["judged"] == 4 and days["not_judged"] == 0
    assert days["caveat"] is None


def test_af8_energy_pending_days_count_as_judged(client, auth):
    def fills(session, owner, car):
        add_event(session, owner, car, datetime(2026, 11, 2, 20), 30, odo=1200)

    build(client, [("OOOO", fills)])
    days = summary(client, auth, start="2026-11-01", end="2026-11-04")["cars"][0]["days"]
    assert days["by_state"]["energy_pending"] > 0 and days["judged"] == 4 and days["not_judged"] == 0


def test_af9_the_new_figures_write_nothing_name_no_driver_and_stay_with_the_owner(client, auth):
    build(client, [("OOO", readings_then_trips_only)])
    other = make_owner(client, "B Cabs", "token-b")
    with client.session_factory() as s:
        before = [(r.id, r.gps_apart_km, r.state) for r in s.scalars(select(DailyReconciliation).order_by(DailyReconciliation.id))]
    body = summary(client, auth)
    with client.session_factory() as s:
        after = [(r.id, r.gps_apart_km, r.state) for r in s.scalars(select(DailyReconciliation).order_by(DailyReconciliation.id))]
    assert before == after and "driver" not in json.dumps(body).lower()
    mine = summary(client, other, period="week")
    assert mine["cars"] == [] and mine["totals"]["not_compared"]["gps_km"] == 0
    assert mine["totals"]["gps_km"] is None
