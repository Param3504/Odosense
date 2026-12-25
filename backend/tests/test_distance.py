from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.config import Settings
from app.engine.distance import build_days
from app.models import (
    DailyReconciliation,
    DayRevision,
    GpsTrip,
    OdometerReading,
    Owner,
    ReconciliationInterval,
    TripSource,
    Vehicle,
    VehicleEvent,
)
from app.services.rebuild import rebuild
from test_upload import add_source, add_vehicles, auth, make_owner, post


def at(day, hour=12, minute=0, month=11):
    return datetime(2026, month, day, hour, minute)


def reading(when, km, source="manual"):
    return SimpleNamespace(recorded_at=when, reading_km=km, source=source)


def trip(start, end, km, source="platform"):
    return SimpleNamespace(started_at=start, ended_at=end, distance_km=km, source=source)


def source(name="platform", coverage="all_movement", priority=100):
    return SimpleNamespace(name=name, coverage=coverage, priority=priority)


def vehicle(max_km=None):
    return SimpleNamespace(odometer_max_km=max_km)


def run(readings, trips=(), sources=None, seen=(), events=(), car=None, settings=None, end=None):
    result = build_days(
        list(readings),
        list(trips),
        sources if sources is not None else [source()],
        [SimpleNamespace(seen_on=d) for d in seen],
        list(events),
        car or vehicle(),
        settings or Settings(),
        (None, end),
    )
    days, intervals = result
    return {row["day"]: row for row in days}, intervals


def d(day, month=11):
    return date(2026, month, day)


def test_gap_is_unexplained_never_negative():
    days, _ = run(
        [reading(at(1), 1000), reading(at(2), 1120)], [trip(at(2, 8), at(2, 9), 100)]
    )
    row = days[d(2)]
    assert row["odo_km"] == 120 and row["gps_km"] == 100
    assert row["unexplained_km"] == 20 and row["state"] == "gap"
    days, _ = run(
        [reading(at(1), 1000), reading(at(2), 1120)], [trip(at(2, 8), at(2, 9), 125)]
    )
    row = days[d(2)]
    assert row["unexplained_km"] == 0 and row["state"] == "ok"
    assert row["counts_for_persistence"] is True


def test_primary_source_is_not_summed():
    sources = [source("chip", "all_movement"), source("platform", "paid_only")]
    trips = [
        trip(at(2, 8), at(2, 9), 60, "chip"),
        trip(at(2, 10), at(2, 11), 50, "platform"),
    ]
    days, _ = run([reading(at(1), 0), reading(at(2), 60)], trips, sources)
    row = days[d(2)]
    assert row["gps_km"] == 60 and row["trip_source"] == "chip"
    assert row["crosscheck_km"] == {"platform": 50}
    assert row["coverage"] == "all_movement"


def test_priority_then_trip_count_then_name():
    readings = [reading(at(1), 0), reading(at(2), 60)]
    sources = [source("a", "all_movement", 5), source("b", "all_movement", 1)]
    trips = [trip(at(2, 8), at(2, 9), 40, "a"), trip(at(2, 10), at(2, 11), 55, "b")]
    row = run(readings, trips, sources)[0][d(2)]
    assert row["trip_source"] == "b" and row["gps_km"] == 55
    assert row["crosscheck_km"] == {"a": 40}
    sources = [source("a", "all_movement", 5), source("b", "all_movement", 5)]
    trips = [
        trip(at(2, 8), at(2, 9), 10, "a"),
        trip(at(2, 10), at(2, 11), 10, "b"),
        trip(at(2, 11), at(2, 11, 30), 10, "b"),
    ]
    row = run(readings, trips, sources)[0][d(2)]
    assert row["trip_source"] == "b" and row["gps_km"] == 20


def test_same_trip_under_two_names_equals_one():
    readings = [reading(at(1), 0), reading(at(2), 30)]
    sources = [source("a"), source("b")]
    both = [trip(at(2, 8), at(2, 9), 30, "a"), trip(at(2, 8), at(2, 9), 30, "b")]
    one = [trip(at(2, 8), at(2, 9), 30, "a")]
    assert run(readings, both, sources)[0][d(2)]["gps_km"] == 30
    assert run(readings, one, sources)[0][d(2)]["gps_km"] == 30


def test_gps_exceeds_odometer_is_a_problem_and_offsets_nothing():
    readings = [reading(at(1), 1000), reading(at(2), 1100), reading(at(3), 1190)]
    trips = [trip(at(2, 8), at(2, 11), 150), trip(at(3, 8), at(3, 10), 60)]
    days, _ = run(readings, trips)
    row = days[d(2)]
    assert row["state"] == "problem" and row["problem"] == "gps_exceeds_odometer"
    assert row["gps_surplus_km"] == 50 and row["unexplained_km"] is None
    assert row["counts_for_persistence"] is False
    nxt = days[d(3)]
    assert nxt["state"] == "gap" and nxt["unexplained_km"] == 30


def test_backward_without_capacity_is_a_problem():
    days, _ = run([reading(at(1), 5000), reading(at(2), 4900)])
    row = days[d(2)]
    assert row["problem"] == "odometer_backward" and row["state"] == "problem"
    assert row["odo_km"] is None and row["unexplained_km"] is None


def test_wrap_accepted_only_when_plausible():
    trips = [trip(at(2, 8), at(2, 10), 150)]
    days, _ = run(
        [reading(at(1), 999900), reading(at(2), 60)], trips, car=vehicle(1000000)
    )
    row = days[d(2)]
    assert row["odo_km"] == 160 and row["reason"] == "odometer_wrap"
    assert row["problem"] == "none" and row["state"] == "ok"
    days, _ = run(
        [reading(at(1), 500000), reading(at(2), 60)], trips, car=vehicle(1000000)
    )
    assert days[d(2)]["problem"] == "odometer_backward"


def test_reset_event_beats_wrap_and_forward_reading():
    event = SimpleNamespace(kind="odometer_reset", effective_at=at(2, 6))
    readings = [reading(at(1), 999900), reading(at(2), 60), reading(at(3), 160)]
    days, _ = run(readings, events=[event], car=vehicle(1000000))
    assert days[d(2)]["state"] == "no_data" and days[d(2)]["reason"] == "reset_boundary"
    assert days[d(3)]["state"] == "gap" and days[d(3)]["odo_km"] == 100
    forward = [reading(at(1), 100), reading(at(2), 500)]
    days, _ = run(forward, events=[event])
    assert days[d(2)]["reason"] == "reset_boundary" and days[d(2)]["odo_km"] is None


def test_no_data_days_and_fleet_latest_day():
    days, _ = run(
        [reading(at(1), 0), reading(at(2), 40)],
        [trip(at(2, 8), at(2, 9), 40)],
        end=d(5),
    )
    assert days[d(1)]["state"] == "no_data" and days[d(1)]["reason"] == "no_odometer"
    for n in (3, 4, 5):
        assert days[d(n)]["state"] == "no_data"
        assert days[d(n)]["counts_for_persistence"] is False
    assert days[d(5)]["gps_km"] == 0


def test_three_day_gap_is_one_interval():
    days, intervals = run(
        [reading(at(1), 0), reading(at(4), 300)], [trip(at(3, 8), at(3, 9), 100)]
    )
    assert len(intervals) == 1
    interval = intervals[0]
    assert interval["days"] == 3 and interval["odo_km"] == 300
    assert interval["unexplained_km"] == 200 and interval["state"] == "gap"
    for n in (2, 3, 4):
        row = days[d(n)]
        assert row["state"] == "interval" and row["unexplained_km"] is None
        assert row["odo_km"] is None and row["interval_index"] == 0
        assert row["reason"] == "multi_day_interval"
        assert row["counts_for_persistence"] is False
    assert days[d(3)]["gps_km"] == 100


def test_interval_with_backward_reading_shows_problem_days():
    days, intervals = run([reading(at(1), 500), reading(at(4), 100)])
    assert intervals[0]["problem"] == "odometer_backward"
    for n in (2, 3, 4):
        assert days[d(n)]["state"] == "problem"
        assert days[d(n)]["problem"] == "odometer_backward"


def test_midnight_trip_is_split_by_time():
    readings = [
        reading(at(2, 0), 0),
        reading(at(3, 0), 50),
        reading(at(4, 0), 100),
    ]
    days, _ = run(readings, [trip(at(2, 23, 30), at(3, 0, 30), 40)])
    assert days[d(3)]["gps_km"] == 20
    assert days[d(4)]["gps_km"] == 20


def paid_only_fleet(coverage, last_day_trip_km):
    readings = [reading(at(n), 1000 + 100 * n) for n in range(1, 26)]
    trips = [trip(at(n, 8), at(n, 9), 70) for n in range(2, 25)]
    trips.append(trip(at(25, 8), at(25, 9), last_day_trip_km))
    return run(readings, trips, [source("platform", coverage)])[0]


def test_paid_only_calibrates_then_judges_excess():
    days = paid_only_fleet("paid_only", 20)
    assert days[d(10)]["state"] == "calibrating"
    assert days[d(10)]["counts_for_persistence"] is False
    assert days[d(24)]["state"] == "ok"
    assert days[d(24)]["unexplained_km"] == 30 and days[d(24)]["excess_km"] == 0
    assert days[d(25)]["state"] == "gap" and days[d(25)]["excess_km"] == 50
    same = paid_only_fleet("all_movement", 70)
    assert same[d(10)]["state"] == "gap" and same[d(24)]["state"] == "gap"


def test_no_gps_offline_versus_shortfall():
    readings = [reading(at(1), 0), reading(at(2), 100)]
    row = run(readings, seen=[d(1)])[0][d(2)]
    assert row["problem"] == "tracker_offline" and row["state"] == "gap"
    assert row["gps_km"] == 0 and row["coverage"] == "none"
    row = run(readings, seen=[d(1), d(2)])[0][d(2)]
    assert row["problem"] == "gps_shortfall" and row["state"] == "gap"
    row = run(readings)[0][d(2)]
    assert row["problem"] == "gps_shortfall" and row["reason"] == "cause_unknown"


def test_stalled_odometer_with_gps_movement():
    days, _ = run(
        [reading(at(1), 1000), reading(at(2), 1000.2)], [trip(at(2, 8), at(2, 10), 80)]
    )
    row = days[d(2)]
    assert row["problem"] == "odometer_stalled" and row["unexplained_km"] is None


def test_series_with_most_readings_is_used():
    readings = [
        reading(at(1), 0, "chip"),
        reading(at(2), 100, "chip"),
        reading(at(3), 200, "chip"),
        reading(at(1), 5000, "manual"),
        reading(at(3), 4000, "manual"),
    ]
    days, _ = run(readings)
    assert days[d(2)]["odometer_source"] == "chip" and days[d(2)]["odo_km"] == 100


def seed_car(session):
    owner = Owner(name="Seed Cabs")
    session.add(owner)
    session.flush()
    car = Vehicle(
        owner_id=owner.id,
        registration="KA01AA0001",
        model="Dzire",
        energy_type="petrol",
        baseline_efficiency=18,
        efficiency_unit="km/l",
    )
    session.add(car)
    session.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
    session.flush()
    return owner, car


def add_reading(session, owner, car, when, km):
    session.add(
        OdometerReading(owner_id=owner.id, vehicle_id=car.id, recorded_at=when, reading_km=km)
    )
    session.flush()


def stored_days(session, car):
    return {
        row.day: row
        for row in session.scalars(
            select(DailyReconciliation).where(DailyReconciliation.vehicle_id == car.id)
        )
    }


def test_revision_marks_changed_days_only(session):
    owner, car = seed_car(session)
    add_reading(session, owner, car, at(1), 1000)
    add_reading(session, owner, car, at(4), 1300)
    first = datetime(2026, 11, 10, 9)
    rebuild(session, owner.id, {car.id}, None, first, "data_changed")
    days = stored_days(session, car)
    assert all(days[d(n)].state == "interval" for n in (2, 3, 4))
    assert all(row.revision_count == 0 for row in days.values())

    second = datetime(2026, 11, 11, 9)
    add_reading(session, owner, car, at(3), 1200)
    rebuild(session, owner.id, {car.id}, None, second, "data_changed")
    days = stored_days(session, car)
    revision = session.scalars(select(DayRevision)).one()
    assert revision.day == d(4) and revision.old_state == "interval"
    assert revision.new_state == "gap" and revision.reason == "data_changed"
    assert days[d(4)].revision_count == 1 and days[d(4)].revised_at == second
    assert days[d(2)].revision_count == 0 and days[d(2)].revised_at is None
    assert days[d(3)].revision_count == 0 and days[d(1)].revision_count == 0


def test_rebuild_twice_is_identical(session):
    owner, car = seed_car(session)
    add_reading(session, owner, car, at(1), 1000)
    add_reading(session, owner, car, at(3), 1100)
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 10), "data_changed")
    add_reading(session, owner, car, at(2), 1050)
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 11), "data_changed")

    def snapshot():
        return [
            (r.day, r.state, r.odo_km, r.gps_km, r.unexplained_km, r.revised_at, r.revision_count)
            for r in sorted(stored_days(session, car).values(), key=lambda r: r.day)
        ]

    before = snapshot()
    count = len(list(session.scalars(select(DayRevision))))
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 12), "data_changed")
    assert snapshot() == before
    assert len(list(session.scalars(select(DayRevision)))) == count


def test_no_data_becoming_computed_is_not_a_revision(session):
    owner, car = seed_car(session)
    add_reading(session, owner, car, at(1), 1000)
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 10), "data_changed")
    assert stored_days(session, car)[d(1)].state == "no_data"
    add_reading(session, owner, car, at(2), 1050)
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 11), "data_changed")
    assert stored_days(session, car)[d(2)].state in ("ok", "gap")
    assert list(session.scalars(select(DayRevision))) == []


def test_settings_changed_reason_is_recorded(session):
    owner, car = seed_car(session)
    add_reading(session, owner, car, at(1), 1000)
    add_reading(session, owner, car, at(2), 1100)
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 10), "data_changed")
    assert stored_days(session, car)[d(2)].state == "gap"
    session.add(
        GpsTrip(
            owner_id=owner.id,
            vehicle_id=car.id,
            started_at=at(2, 8),
            ended_at=at(2, 9),
            distance_km=100,
            source="platform",
        )
    )
    session.flush()
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 11), "settings_changed")
    revision = session.scalars(select(DayRevision)).one()
    assert revision.reason == "settings_changed" and revision.new_state == "ok"


def test_other_cars_get_rows_for_the_fleet_latest_day(session):
    owner, car = seed_car(session)
    other = Vehicle(
        owner_id=owner.id,
        registration="KA01AA0002",
        model="Dzire",
        energy_type="petrol",
        baseline_efficiency=18,
        efficiency_unit="km/l",
    )
    session.add(other)
    session.flush()
    add_reading(session, owner, car, at(1), 0)
    add_reading(session, owner, other, at(1), 0)
    rebuild(session, owner.id, {car.id, other.id}, None, datetime(2026, 11, 10), "data_changed")
    add_reading(session, owner, car, at(3), 100)
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 11), "data_changed")
    days = stored_days(session, other)
    assert days[d(3)].state == "no_data"


def test_reset_event_and_interval_rows_are_stored(session):
    owner, car = seed_car(session)
    add_reading(session, owner, car, at(1), 0)
    add_reading(session, owner, car, at(4), 300)
    session.add(
        VehicleEvent(
            owner_id=owner.id, vehicle_id=car.id, kind="odometer_reset", effective_at=at(2), note=""
        )
    )
    session.flush()
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 10), "data_changed")
    days = stored_days(session, car)
    assert days[d(3)].reason == "reset_boundary"
    assert list(session.scalars(select(ReconciliationInterval))) == []


def test_interval_row_links_days(session):
    owner, car = seed_car(session)
    add_reading(session, owner, car, at(1), 0)
    add_reading(session, owner, car, at(4), 300)
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 10), "data_changed")
    interval = session.scalars(select(ReconciliationInterval)).one()
    days = stored_days(session, car)
    assert {days[d(n)].interval_id for n in (2, 3, 4)} == {interval.id}
    assert interval.owner_id == owner.id and interval.days == 3


def test_patch_sets_capacity_and_rebuilds(client, auth):
    add_vehicles(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    vid = client.get("/vehicles", headers=auth).json()[0]["id"]
    odo = "registration,recorded_at,reading_km\n"
    post(
        client,
        auth,
        "odometer",
        odo + "KA01AA0001,2026-11-01T12:00:00,999900\nKA01AA0001,2026-11-02T12:00:00,60\n",
    )
    days = client.get(f"/vehicles/{vid}/days", headers=auth).json()["days"]
    assert days[-1]["problem"] == "odometer_backward"
    response = client.patch(
        f"/vehicles/{vid}", json={"odometer_max_km": 1000000, "note": "wraps at a million"}, headers=auth
    )
    assert response.status_code == 200 and response.json()["odometer_max_km"] == 1000000
    days = client.get(f"/vehicles/{vid}/days", headers=auth).json()["days"]
    assert days[-1]["odo_km"] == 160 and days[-1]["reason"] == "odometer_wrap"
    assert days[-1]["revision_count"] == 1 and len(days[-1]["revisions"]) == 1
    assert client.get("/vehicles", headers=auth).json()[0]["odometer_max_km"] == 1000000
    assert client.patch(f"/vehicles/{vid}", json={"odometer_max_km": 0}, headers=auth).status_code == 422
    assert client.patch(f"/vehicles/{vid}", json={"odometer_max_km": None}, headers=auth).status_code == 200
    assert client.patch(f"/vehicles/{vid}", json={"odometer_max_km": 5}, headers=other).status_code == 404
    assert client.get(f"/vehicles/{vid}/days", headers=other).status_code == 404
    assert client.get(f"/vehicles/{vid}/days").status_code == 401
    assert client.patch(f"/vehicles/{vid}", json={"odometer_max_km": 5}).status_code == 401


def test_days_endpoint_range_and_rebuild_route(client, auth):
    add_vehicles(client, auth)
    vid = client.get("/vehicles", headers=auth).json()[0]["id"]
    odo = "registration,recorded_at,reading_km\n"
    rows = "".join(f"KA01AA0001,2026-10-{n:02d}T12:00:00,{n * 10}\n" for n in range(1, 31))
    post(client, auth, "odometer", odo + rows)
    body = client.get(f"/vehicles/{vid}/days", headers=auth).json()
    assert len(body["days"]) == 30 and body["days"][0]["day"] == "2026-10-01"
    body = client.get(
        f"/vehicles/{vid}/days?from=2026-10-10&to=2026-10-12", headers=auth
    ).json()
    assert [row["day"] for row in body["days"]] == ["2026-10-10", "2026-10-11", "2026-10-12"]
    result = client.post("/rebuild", headers=auth).json()
    assert result == {"vehicles": 1, "days": 30}
    assert client.post("/rebuild").status_code == 401


def test_sources_accept_priority(client, auth):
    response = client.post(
        "/sources", json={"name": "chip", "coverage": "all_movement", "priority": 5}, headers=auth
    )
    assert response.json()["priority"] == 5
    assert add_source(client, auth).json()["priority"] == 100
    assert {s["priority"] for s in client.get("/sources", headers=auth).json()} == {5, 100}


def test_upload_drives_primary_source_end_to_end(client, auth):
    add_vehicles(client, auth)
    client.post("/sources", json={"name": "chip", "coverage": "all_movement"}, headers=auth)
    add_source(client, auth, "platform", "paid_only")
    vid = client.get("/vehicles", headers=auth).json()[0]["id"]
    post(
        client,
        auth,
        "odometer",
        "registration,recorded_at,reading_km\n"
        "KA01AA0001,2026-11-01T12:00:00,0\nKA01AA0001,2026-11-02T12:00:00,60\n",
    )
    post(
        client,
        auth,
        "trips",
        "registration,started_at,ended_at,distance_km,source\n"
        "KA01AA0001,2026-11-02T08:00:00,2026-11-02T09:00:00,60,chip\n"
        "KA01AA0001,2026-11-02T10:00:00,2026-11-02T11:00:00,50,platform\n",
    )
    row = client.get(f"/vehicles/{vid}/days", headers=auth).json()["days"][-1]
    assert row["gps_km"] == 60 and row["trip_source"] == "chip"
    assert row["crosscheck_km"] == {"platform": 50}
    assert row["state"] == "ok"
