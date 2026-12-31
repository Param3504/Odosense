from datetime import date, datetime

from sqlalchemy import select

from app.models import DailyReconciliation, EnergyWindow, Flag, OdometerReading, Owner
from app.services.rebuild import rebuild
from test_energy import add_event
from test_flagging import add_pattern
from test_report import NOW, build, report
from test_summary import summary
from shownless import plain
from test_upload import auth, make_owner


def days_of(client, auth, car_id):
    rows = client.get(f"/vehicles/{car_id}/days", headers=auth).json()["days"]
    return {r["day"]: r for r in rows}


def set_resolution(client, auth, car_id, value):
    return client.patch(
        f"/vehicles/{car_id}",
        json={"odometer_resolution_km": value, "note": "step read from the dashboard"},
        headers=auth,
    )


def gap_car(gps):
    def extra(session, owner, car):
        add_pattern(session, owner, car, "GGGGG", gap_gps=gps, baseline=False)

    return extra


def stored(client, car_id):
    with client.session_factory() as s:
        return list(
            s.scalars(
                select(DailyReconciliation)
                .where(DailyReconciliation.vehicle_id == car_id, DailyReconciliation.day >= date(2026, 11, 1))
                .order_by(DailyReconciliation.day)
            )
        )


def test_ae1_a_gap_inside_the_resolution_is_ok_with_a_reason_and_does_not_persist(client, auth):
    ids = build(client, [("", gap_car(89.5))])
    assert [r.state for r in stored(client, ids[0])] == ["gap"] * 5
    with client.session_factory() as s:
        assert s.scalars(select(Flag).where(Flag.kind == "distance_persistent")).all()
    assert set_resolution(client, auth, ids[0], 10).status_code == 200
    rows = stored(client, ids[0])
    assert {(r.state, r.reason, r.counts_for_persistence) for r in rows} == {("ok", "within_reading_rounding", False)}
    assert [r.unexplained_km for r in rows] == [10.5] * 5
    with client.session_factory() as s:
        live = s.scalars(select(Flag).where(Flag.kind == "distance_persistent", Flag.status != "withdrawn")).all()
        assert live == []
    distance = summary(client, auth)["cars"][0]["distance"]
    assert plain(distance["split"]["within_tolerance"]) == {"days": 5, "km": 52.5, "of_which_rounding_km": 52.5}
    assert summary(client, auth)["totals"]["split"]["within_tolerance"]["of_which_rounding_km"] == 52.5


def test_ae1_the_cumulative_rule_still_adds_rounded_days(client, auth):
    def extra(session, owner, car):
        add_pattern(session, owner, car, "G" * 7, gap_gps=89.5, baseline=False)
        car.odometer_resolution_km = 10

    build(client, [("", extra)])
    with client.session_factory() as s:
        kinds = {f.kind for f in s.scalars(select(Flag).where(Flag.status != "withdrawn"))}
    assert "distance_cumulative" in kinds and "distance_persistent" not in kinds


def test_ae1_a_gap_above_tolerance_and_resolution_is_still_a_gap(client, auth):
    ids = build(client, [("", gap_car(75.0))])
    assert set_resolution(client, auth, ids[0], 10).status_code == 200
    assert [r.state for r in stored(client, ids[0])] == ["gap"] * 5


def test_ae1_gps_above_the_odometer_inside_the_resolution_is_ok(client, auth):
    ids = build(client, [("", gap_car(110.5))])
    assert [r.problem for r in stored(client, ids[0])] == ["gps_exceeds_odometer"] * 5
    assert set_resolution(client, auth, ids[0], 10).status_code == 200
    assert {(r.state, r.reason) for r in stored(client, ids[0])} == {("ok", "within_reading_rounding")}


def test_ae1_no_resolution_is_the_behaviour_before(client, auth):
    ids = build(client, [("", gap_car(89.5))])
    before = [(r.state, r.reason, r.counts_for_persistence, r.excess_km) for r in stored(client, ids[0])]
    assert set_resolution(client, auth, ids[0], 10).status_code == 200
    assert set_resolution(client, auth, ids[0], None).status_code == 200
    assert [(r.state, r.reason, r.counts_for_persistence, r.excess_km) for r in stored(client, ids[0])] == before


def test_ae1_the_range_and_the_owner_are_checked(client, auth):
    ids = build(client, ["OOO"])
    for bad in (0, -1, 1001):
        assert set_resolution(client, auth, ids[0], bad).status_code == 422
    assert set_resolution(client, auth, ids[0], 1000).json()["odometer_resolution_km"] == 1000
    other = make_owner(client, "B Cabs", "token-b")
    assert set_resolution(client, other, ids[0], 10).status_code == 404


def test_ae1_the_window_uncertainty_includes_the_resolution(client, auth):
    def fills(session, owner, car):
        add_event(session, owner, car, datetime(2026, 11, 1, 20), 30, odo=1100)
        add_event(session, owner, car, datetime(2026, 11, 5, 20), 22, odo=1500)

    ids = build(client, [("OOOOOO", fills)])

    def window():
        with client.session_factory() as s:
            return s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None))).one()

    before = window()
    assert set_resolution(client, auth, ids[0], 10).status_code == 200
    after = window()
    assert after.uncertainty_km == round(before.uncertainty_km + min(10, 0.01 * after.distance_km), 3)
    assert after.distance_km == before.distance_km and after.boundary_estimated == before.boundary_estimated


def test_ae1_rounding_cannot_make_an_honest_reading_look_held(client, auth):
    def wrong(session, owner, car):
        session.flush()
        reading = session.scalars(
            select(OdometerReading).where(
                OdometerReading.vehicle_id == car.id, OdometerReading.recorded_at == datetime(2026, 11, 3, 12)
            )
        ).one()
        reading.reading_km += 11.5

    ids = build(client, [("OOOOO", wrong)])
    assert len(report(client, auth)["checks"]["odometer_readings_held"]) == 1
    assert set_resolution(client, auth, ids[0], 50).status_code == 200
    assert report(client, auth)["checks"]["odometer_readings_held"] == []


def test_ae1_the_suggestion_is_listed_and_applies_nothing(client, auth):
    ids = build(client, ["O" * 8, "O" * 5])
    rows = {r["vehicle_id"]: r for r in report(client, auth)["checks"]["odometer_resolution"]}
    assert rows[ids[0]]["suggested_step_km"] is None
    assert "no resolution is offered" in rows[ids[0]]["suggestion"]
    assert rows[ids[1]]["suggestion"] is None and rows[ids[1]]["text"] == "odometer readings assumed exact"
    cars = client.get("/vehicles", headers=auth).json()
    assert all(c["odometer_resolution_km"] is None for c in cars)
    assert set_resolution(client, auth, ids[0], 100).status_code == 200
    listed = {r["vehicle_id"]: r for r in report(client, auth)["checks"]["odometer_resolution"]}
    assert listed[ids[1]]["resolution_effect"] is None
    assert listed[ids[0]]["resolution_effect"]["step_km"] == 100
