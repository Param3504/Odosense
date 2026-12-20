import json
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.models import (
    DailyReconciliation,
    EnergyWindow,
    Flag,
    GpsTrip,
    OdometerReading,
    ReconciliationInterval,
    Vehicle,
)
from test_energy import add_event
from test_report import NOW, build, report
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
        f"{days['not_judged']} of {days['with_rows']} days were not judged (no data, interval, "
        "calibrating or problem); they are not counted as ok."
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
    assert entry["not_judged_qty"] == entry["used_qty"] and entry["expected_qty"] == 0.0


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
