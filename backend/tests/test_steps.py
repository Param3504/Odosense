import json

from sqlalchemy import func, select

from app.config import Settings
from app.db import Base
from app.engine.steps import StepPoint, find_steps
from app.models import DecisionLog, Flag, OdometerReading, OdometerStepReset, Owner, Vehicle, VehicleEvent
from app.services.rebuild import rebuild
from app.timeutil import now_ist
from test_decisions import log
from test_readings import NOW, at, days_of, results_of, scene
from test_report import report
from test_summary import summary
from test_tripmeter import THREE, lows
from test_upload import auth, make_owner

WORDS = ("driver", "tampering", "theft", "fraud")


def stepped(count_after=6):
    return [150000.0 + 100 * i for i in range(6)] + [120.0 + 100 * i for i in range(1, count_after + 1)]


def run(client, figures, **kwargs):
    return scene(client, figures, [100.0] * (len(figures) - 1), **kwargs)


def steps(client, auth):
    return report(client, auth)["checks"]["odometer_steps"]


def flags(client):
    with client.session_factory() as s:
        return list(s.scalars(select(Flag).where(Flag.kind == "odometer_problem")))


def post(client, auth, reading_id, note="replaced cluster, checked the car"):
    body = {"note": note} if note is not None else {}
    return client.post(f"/odometer-readings/{reading_id}/reset", json=body, headers=auth)


def delete(client, auth, reading_id, note="put back"):
    return client.request("DELETE", f"/odometer-readings/{reading_id}/reset", json={"note": note}, headers=auth)


def test_at1_an_honest_step_down_is_listed_and_still_flagged_with_the_continues_sentence(client, auth):
    car_id, ids = run(client, stepped())
    rows = steps(client, auth)
    assert len(rows) == 1
    row = rows[0]
    assert row["odometer_reading_id"] == ids[6] and row["continues"] is True and row["state"] == "open"
    assert row["from_km"] == 150500.0 and row["to_km"] == 220.0 and row["readings_since"] == 5
    assert row["text"] == (
        "KA01AA0001: the odometer dropped from 150500.0 km to 220.0 km on 2026-11-07 and continues from "
        "220.0 km. The data cannot say why. Check the car."
    )
    days = days_of(client, car_id)
    assert days[7].problem == "odometer_backward" and days[7].odo_km is None
    assert all(r.problem != "gps_exceeds_odometer" for r in days.values())
    found = flags(client)
    assert len(found) == 1
    assert "The readings continue from the lower figure; it may be a replaced instrument. See Odometer steps." in found[0].explanation
    assert report(client, auth)["headline"]["waiting_for_you"]["items"] == [{"kind": "odometer_steps", "count": 1}]


def test_at2_recording_needs_a_note_then_the_step_day_is_a_reset_boundary(client, auth):
    car_id, ids = run(client, stepped(2))
    assert flags(client)[0].status == "open"
    for body in ({}, {"note": ""}, {"note": "   "}, {"note": "x" * 501}):
        refused = client.post(f"/odometer-readings/{ids[6]}/reset", json=body, headers=auth)
        assert refused.status_code == 422
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(OdometerStepReset)) == 0
        assert s.scalar(select(func.count()).select_from(DecisionLog)) == 0
        events_before = s.scalar(select(func.count()).select_from(VehicleEvent))
        readings_before = [(r.id, r.reading_km, r.recorded_at) for r in s.scalars(select(OdometerReading).order_by(OdometerReading.id))]
    ok = post(client, auth, ids[6])
    assert ok.status_code == 200 and ok.json()["state"] == "recorded"
    days = days_of(client, car_id)
    assert days[7].reason == "reset_boundary" and days[7].problem == "none"
    assert all(r.problem != "odometer_backward" for r in days.values())
    assert all(f.status != "open" for f in flags(client))
    body = report(client, auth)
    row = body["checks"]["odometer_steps"][0]
    assert row["state"] == "recorded" and row["recorded_text"].endswith(": replaced cluster, checked the car")
    assert body["headline"]["waiting_for_you"]["total"] == 0
    entries = log(client)
    assert [(e.kind, e.choice, e.leaves_evidence_out) for e in entries] == [("odometer_reset_recorded", "recorded", True)]
    assert entries[0].effect["from_km"] == 150500.0 and entries[0].effect["reversible"] is True
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(VehicleEvent)) == events_before
        assert [(r.id, r.reading_km, r.recorded_at) for r in s.scalars(select(OdometerReading).order_by(OdometerReading.id))] == readings_before


def test_at3_removing_the_reset_brings_the_step_and_the_problem_back(client, auth):
    car_id, ids = run(client, stepped(2))
    post(client, auth, ids[6])
    refused = client.request("DELETE", f"/odometer-readings/{ids[6]}/reset", json={"note": " "}, headers=auth)
    assert refused.status_code == 422
    assert delete(client, auth, ids[6]).status_code == 200
    row = steps(client, auth)[0]
    assert row["state"] == "open" and row["recorded_text"] is None
    assert days_of(client, car_id)[7].problem == "odometer_backward"
    entries = log(client)
    assert [e.kind for e in entries] == ["odometer_reset_recorded", "odometer_reset_removed"]
    assert entries[1].reverses_id == entries[0].id and entries[1].leaves_evidence_out is False
    assert delete(client, auth, ids[6]).status_code == 409
    assert post(client, auth, ids[6]).status_code == 200
    assert steps(client, auth)[0]["state"] == "recorded"


def test_at4_a_low_last_reading_is_listed_without_an_action_and_does_not_wait(client, auth):
    figures = [150000.0 + 100 * i for i in range(6)] + [120.0]
    car_id, ids = run(client, figures)
    row = steps(client, auth)[0]
    assert row["continues"] is False and row["readings_since"] == 0
    assert "no later reading continues from 120.0 km yet" in row["text"]
    refused = post(client, auth, ids[6])
    assert refused.status_code == 422
    body = report(client, auth)
    assert body["headline"]["waiting_for_you"]["items"] == []
    assert "The readings continue from the lower figure" not in flags(client)[0].explanation


def test_at5_a_series_that_drops_and_returns_is_a_trip_meter_not_a_step(client, auth):
    car_id, ids = run(client, lows(*THREE))
    body = report(client, auth)
    assert body["checks"]["odometer_steps"] == []
    assert len(body["checks"]["odometer_trip_meter"]) == 1


def test_at6_one_isolated_low_among_good_readings_is_the_wrong_reading_hold(client, auth):
    car_id, ids = scene(client, [1000, 1020, 1200], [100, 100])
    assert [(r.state, r.hold_reason) for r in results_of(client, car_id)] == [("held", "wrong_reading")]
    assert steps(client, auth) == []


def test_at7_a_reading_covered_by_a_vehicle_events_reset_is_no_step(client, auth):
    car_id, ids = run(client, stepped())
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(VehicleEvent(owner_id=owner.id, vehicle_id=car_id, kind="odometer_reset", effective_at=at(7, 6)))
        s.commit()
        rebuild(s, owner.id, {car_id}, None, NOW, "data_changed")
        s.commit()
    assert steps(client, auth) == []
    assert all(r.problem != "odometer_backward" for r in days_of(client, car_id).values())


def test_at8_a_wrap_explained_by_the_recorded_maximum_is_no_step(client, auth):
    figures = [999700.0, 999800.0, 999900.0, 50.0, 150.0, 250.0]
    car_id, ids = run(client, figures)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.get(Vehicle, car_id).odometer_max_km = 1000000.0
        s.commit()
        rebuild(s, owner.id, {car_id}, None, NOW, "data_changed")
        s.commit()
    assert steps(client, auth) == []
    assert all(r.problem != "odometer_backward" for r in days_of(client, car_id).values())


def test_at9_another_owners_reading_is_404_two_owners_are_apart_and_reads_write_nothing(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    car_id, ids = run(client, stepped(2))
    assert post(client, other, ids[6]).status_code == 404
    assert delete(client, other, ids[6]).status_code == 404
    assert report(client, other)["checks"]["odometer_steps"] == []
    assert client.post("/odometer-readings/99999/reset", json={"note": "x"}, headers=auth).status_code == 404

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    body = report(client, auth)
    summary(client, auth)
    assert counts() == before
    text = json.dumps(body).lower()
    assert not any(word in text for word in WORDS)


def test_at10_a_second_rebuild_gives_the_same_rows(client, auth):
    car_id, ids = run(client, stepped())
    post(client, auth, ids[6])

    def rows():
        report_rows = steps(client, auth)
        return report_rows, [(d, r.state, r.problem, r.reason) for d, r in sorted(days_of(client, car_id).items())]

    first = rows()
    client.post("/rebuild", headers=auth)
    assert rows() == first


def test_at11_the_tables_carry_owner_id_and_the_pure_finder_follows_the_rule(session):
    from sqlalchemy import inspect

    inspector = inspect(session.get_bind())
    for table in ("odometer_step_resets", "odometer_step_results"):
        assert "owner_id" in {c["name"] for c in inspector.get_columns(table)}
    from datetime import datetime, timedelta

    base = datetime(2026, 11, 1, 12)

    def pts(*figures):
        return [StepPoint(i + 1, base + timedelta(days=i), km) for i, km in enumerate(figures)]

    vehicle = Vehicle(owner_id=1, registration="X", energy_type="petrol", odometer_max_km=None)
    found = find_steps(pts(500.0, 600.0, 100.0, 200.0), [], vehicle, Settings())
    assert [(s["from_km"], s["to_km"], s["continues"], s["readings_since"]) for s in found] == [(600.0, 100.0, True, 1)]
    returned = find_steps(pts(500.0, 600.0, 100.0, 650.0), [], vehicle, Settings())
    assert returned[0]["continues"] is False
    assert find_steps(pts(500.0, 600.0, 100.0), [base + timedelta(days=2)], vehicle, Settings()) == []


def test_at_the_step_waits_and_the_caveat_names_its_age(client, auth):
    from datetime import timedelta

    from app.models import HoldMark

    car_id, ids = run(client, stepped())
    with client.session_factory() as s:
        for mark in s.scalars(select(HoldMark).where(HoldMark.kind == "odometer_step")):
            mark.first_seen_on = now_ist().date() - timedelta(days=20)
        s.commit()
    row = steps(client, auth)[0]
    assert row["waiting_days"] == 20
    held = report(client, auth)["headline"]["not_fully_checked"]["cars"][0]
    assert held["text"] == "not fully checked: 1 odometer step waiting for 20 days"
    assert held["items"] == [{"kind": "odometer_step", "count": 1, "oldest_waiting_days": 20}]
