from datetime import date, datetime, timedelta

from sqlalchemy import select

from app.config import Settings
from app.engine.distance import effective_resolution
from app.models import EnergyWindow, Flag, GpsTrip, OdometerReading, ReconciliationInterval
from test_energy import add_event
from test_notes import big_fill_sixty, capacity_car
from test_report import build, report
from test_resolution import days_of, gap_car, set_resolution, stored
from test_upload import auth, make_owner

BASE = date(2026, 9, 5)
START = datetime(2026, 9, 4, 12)


def weekly(session, owner, car, offset=5, weeks=11, gps=700.0):
    total = 1000.0
    for k in range(1, weeks + 1):
        noon = START + timedelta(days=7 * k)
        total += 700 + (offset if k == 1 else 0)
        session.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id, recorded_at=noon, reading_km=total))
        session.add(
            GpsTrip(
                owner_id=owner.id,
                vehicle_id=car.id,
                started_at=noon - timedelta(days=6),
                ended_at=noon - timedelta(days=1),
                distance_km=gps,
                source="platform",
            )
        )
    session.flush()


def test_aj1_four_twelve_km_gap_days_stay_a_gap_with_a_recorded_step_of_100(client, auth):
    ids = build(client, [("", gap_car(88.0))])
    assert set_resolution(client, auth, ids[0], 100).status_code == 200
    assert [r.state for r in stored(client, ids[0])] == ["gap"] * 5
    with client.session_factory() as s:
        assert s.scalars(select(Flag).where(Flag.kind == "distance_persistent", Flag.status != "withdrawn")).all()


def test_aj2_a_difference_just_over_the_tolerance_on_a_100_km_day_is_rounding(client, auth):
    ids = build(client, [("", gap_car(89.5))])
    assert [r.state for r in stored(client, ids[0])] == ["gap"] * 5
    assert set_resolution(client, auth, ids[0], 100).status_code == 200
    rows = stored(client, ids[0])
    assert {(r.state, r.reason, r.counts_for_persistence) for r in rows} == {("ok", "within_reading_rounding", False)}


def test_aj3_the_allowance_is_the_smaller_of_the_step_and_the_cap_share(client, auth):
    assert effective_resolution(10, 700, 0.01) == 7
    assert effective_resolution(100, 100, 0.01) == 1
    assert effective_resolution(5, 700, 0.01) == 5
    assert effective_resolution(None, 700, 0.01) == 0
    assert effective_resolution(10, 700, 0) == 0
    assert effective_resolution(10, None, 0.01) == 0


def weekly_states(client, car_id):
    with client.session_factory() as s:
        rows = s.scalars(select(ReconciliationInterval).where(ReconciliationInterval.vehicle_id == car_id)).all()
        return {(r.state, r.reason) for r in rows if r.odo_km == 700}


def test_aj3_a_weekly_unit_allows_up_to_seven_km(client, auth):
    ids = build(client, [("", lambda s, o, c: weekly(s, o, c, gps=623.0))], start=BASE)
    assert weekly_states(client, ids[0]) == {("gap", None)}
    assert set_resolution(client, auth, ids[0], 10).status_code == 200
    assert weekly_states(client, ids[0]) == {("ok", "within_reading_rounding")}
    ids = build(client, [("", lambda s, o, c: weekly(s, o, c, gps=622.0))], start=BASE)
    assert set_resolution(client, auth, ids[0], 10).status_code == 200
    assert weekly_states(client, ids[0]) == {("gap", None)}


def effect(client, auth, car_id):
    return next(c for c in client.get("/vehicles", headers=auth).json() if c["id"] == car_id)["resolution_effect"]


def test_aj4_the_suggestion_is_withheld_on_ordinary_days_and_offered_on_weekly_readings(client, auth):
    ids = build(client, ["O" * 8]) + build(client, [("", weekly)], start=BASE)
    rows = {r["vehicle_id"]: r for r in report(client, auth)["checks"]["odometer_resolution"]}
    daily = rows[ids[0]]
    assert daily["suggested_step_km"] is None
    assert daily["suggestion"] == (
        "readings of KA01AA0001 are all multiples of 100 km; this is more than can be allowed as "
        "rounding on a usual 100 km reading, so no resolution is offered; the watch row is how a "
        "small leak is seen"
    )
    assert rows[ids[1]]["suggested_step_km"] == 5
    assert "multiples of 5 km; record the resolution" in rows[ids[1]]["suggestion"]


def test_aj5_resolution_effect_equals_the_stored_rows(client, auth):
    ids = build(client, [("OOOOOO", None)])
    assert effect(client, auth, ids[0]) is None
    body = set_resolution(client, auth, ids[0], 100).json()
    rows = [r for r in stored(client, ids[0]) if r.odo_km is not None]
    assert body["resolution_effect"] == effect(client, auth, ids[0])
    fig = body["resolution_effect"]
    assert fig["step_km"] == 100 and fig["usual_unit_odometer_km"] == 100.0
    assert fig["allowed_km_per_reading"] == 1.0
    assert fig["readings_per_week"] == len(rows) / 4
    assert fig["ignored_km_per_week"] == round(1.0 * len(rows) / 4, 3)
    assert "Recording 100 km lets up to 1 km of difference on each reading pass as rounding" in fig["text"]
    assert "Your step of 100 km is larger than the allowance; only 1 km is used." in fig["text"]
    assert "Larger differences are judged as before." in fig["text"]


def test_aj5_with_no_history_the_figures_are_null_and_the_text_says_so(client, auth):
    ids = build(client, [""])
    fig = set_resolution(client, auth, ids[0], 10).json()["resolution_effect"]
    assert fig["usual_unit_odometer_km"] is None and fig["allowed_km_per_reading"] is None
    assert fig["readings_per_week"] is None and fig["ignored_km_per_week"] is None
    assert fig["text"] == "no history yet; each reading is allowed at most 1 percent of its own odometer km"


def test_aj6_a_cap_share_of_zero_is_the_behaviour_before_the_allowance(client, auth):
    ids = build(client, [("", gap_car(89.5))])
    assert set_resolution(client, auth, ids[0], 100).status_code == 200
    assert {r.state for r in stored(client, ids[0])} == {"ok"}
    assert client.put("/settings", json={"resolution_cap_share": 0}, headers=auth).status_code == 200
    assert client.post("/rebuild", headers=auth).status_code == 200
    assert [r.state for r in stored(client, ids[0])] == ["gap"] * 5
    assert client.put("/settings", json={"resolution_cap_share": 0.06}, headers=auth).status_code == 422
    assert client.put("/settings", json={"resolution_cap_share": 0.05, "note": "checked"}, headers=auth).status_code == 200


def test_aj6_the_default_is_one_percent():
    assert Settings().resolution_cap_share == 0.01


def test_aj7_the_window_uncertainty_adds_the_capped_figure(client, auth):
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


def test_aj8_a_fill_corrected_but_still_over_capacity_shows_both_quantities(client, auth):
    capacity_car(client, auth, corrected=50)
    row = report(client, auth)["checks"]["fills_held"][0]
    assert row["uploaded_quantity"] == 60 and row["corrected_quantity"] == 50 and row["quantity"] == 50
    assert row["text"] == (
        "A fill of 60.00 litre on 2026-11-02T20:00:00 was uploaded; you corrected it to 50.00 litre, "
        "which is still more than the car can hold (40.00 litre). Keep the uploaded figure, or "
        "enter the right quantity."
    )
    waiting = report(client, auth)["headline"]["waiting_for_you"]
    assert waiting["items"] == [{"kind": "fills_held", "count": 1}] and waiting["total"] == 1


def test_aj8_an_uncorrected_fill_has_the_old_text_and_a_null_correction(client, auth):
    build(client, [("OOOO", big_fill_sixty)])
    row = report(client, auth)["checks"]["fills_held"][0]
    assert row["uploaded_quantity"] == 60 and row["corrected_quantity"] is None
    assert row["text"].startswith("A fill of 60.00 litre on 2026-11-02T20:00:00 is held out of the energy check")
