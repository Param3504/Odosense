from datetime import datetime

from shownless import no_period
from sqlalchemy import func, select

from app.models import EnergyEvent, HoldMark, OdometerReading, TripResult, TripReview
from app.services.rebuild import rebuild
from test_energy import add_event
from test_matches import CAR
from test_notes import big_fill, pending_match
from test_report import NOW, build, report
from test_summary import summary
from test_trips import fast, trip_id
from test_upload import auth, make_owner


def marks(client):
    with client.session_factory() as s:
        return sorted((m.kind, m.subject_id, m.first_seen_on.isoformat()) for m in s.scalars(select(HoldMark)))


def again(client, owner_id, when):
    with client.session_factory() as s:
        rebuild(s, owner_id, {1}, None, when, "data_changed")
        s.commit()


def test_ah1_a_hold_older_than_the_limit_names_the_car(client, auth):
    ids = build(client, [("OOOOO", fast())])
    young = report(client, auth, as_of="2026-12-15")["headline"]["not_fully_checked"]
    assert no_period(young) == {"count": 0, "cars": []}
    old = report(client, auth, as_of="2026-12-16")["headline"]["not_fully_checked"]
    assert old["count"] == 1
    assert old["cars"] == [
        {
            "vehicle_id": ids[0],
            "registration": "KA01AA0001",
            "oldest_waiting_days": 15,
            "items": [{"kind": "trip", "count": 1, "oldest_waiting_days": 15}],
            "text": "not fully checked: 1 trip held for 15 days",
        }
    ]


def test_ah2_a_rebuild_keeps_first_sight_and_a_decision_removes_the_mark(client, auth):
    build(client, [("OOOOO", fast())])
    trip = trip_id(client)
    assert marks(client) == [("trip", trip, "2026-12-01")]
    again(client, 1, datetime(2026, 12, 20, 9))
    assert marks(client) == [("trip", trip, "2026-12-01")]
    assert client.post(f"/trips/{trip}/review", json={"status": "excluded", "note": "checked"}, headers=auth).status_code == 200
    assert marks(client) == []
    assert report(client, auth, as_of="2027-03-01")["headline"]["not_fully_checked"]["count"] == 0


def test_ah3_a_trip_says_how_long_it_has_waited_and_what_it_keeps(client, auth):
    build(client, [("OOOOO", fast())])
    row = report(client, auth, as_of="2026-12-05")["checks"]["implausible_trips"][0]
    assert row["waiting_days"] == 4
    assert row["keeps"] == {"days": 1, "odometer_km": 100.0, "odometer_km_shown": "100.0"}


def test_ah3_an_interval_trip_keeps_the_whole_reading(client, auth):
    build(client, [("NNNNNNO", fast(day=3))])
    row = report(client, auth)["checks"]["implausible_trips"][0]
    assert row["keeps"] == {"days": 7, "odometer_km": 700.0, "odometer_km_shown": "700.0"}


def test_ah3_a_held_reading_and_fill_say_what_they_keep(client, auth):
    def wrong(session, owner, car):
        session.flush()
        reading = session.scalars(
            select(OdometerReading).where(
                OdometerReading.vehicle_id == car.id, OdometerReading.recorded_at == datetime(2026, 11, 3, 12)
            )
        ).one()
        reading.reading_km += 900

    build(client, [("OOOOO", wrong), ("OOOO", big_fill)])
    checks = report(client, auth, as_of="2026-12-03")["checks"]
    reading = checks["odometer_readings_held"][0]
    assert reading["waiting_days"] == 2 and reading["keeps"] == {"days": 2, "judged_as_one": True}
    fill = checks["fills_held"][0]
    assert fill["waiting_days"] == 2 and fill["keeps"] == {"quantity": 90, "quantity_shown": "90.00", "unit": "litre"}


def test_ah3_a_registration_hold_counts_against_its_candidate_car(client, auth):
    pending_match(client, auth)
    row = report(client, auth)["checks"]["registration_matches_held"][0]
    assert row["keeps"] == {"rows": 1} and row["waiting_days"] == 0
    later = report(client, auth, as_of="2030-01-01")["headline"]["not_fully_checked"]
    assert [c["registration"] for c in later["cars"]] == [CAR]
    assert later["cars"][0]["vehicle_id"] == row["candidate_vehicle_id"]


def test_ah4_age_decides_nothing(client, auth):
    build(client, [("OOOOO", fast())])
    again(client, 1, datetime(2027, 6, 1, 9))
    report(client, auth, as_of="2027-06-01")
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(TripReview)) == 0
        assert s.scalars(select(TripResult)).one().state == "undecided"


def test_ah5_a_preview_writes_no_mark_the_setting_has_a_range_and_owners_are_apart(client, auth):
    build(client, [("OOOOO", fast())])
    with client.session_factory() as s:
        for mark in s.scalars(select(HoldMark)):
            s.delete(mark)
        s.commit()
    preview = client.post("/settings/preview", json={"hold_age_days": 2}, headers=auth)
    assert preview.status_code == 200 and marks(client) == []
    for bad in (0, 91):
        assert client.put("/settings", json={"hold_age_days": bad}, headers=auth).status_code == 422
    assert client.put("/settings", json={"hold_age_days": 1}, headers=auth).status_code == 200
    assert len(marks(client)) == 1
    other = make_owner(client, "B Cabs", "token-b")
    theirs = report(client, other, as_of="2030-01-01")["headline"]["not_fully_checked"]
    assert no_period(theirs) == {"count": 0, "cars": []}


def test_ah_a_read_writes_no_mark_and_the_summary_names_the_car(client, auth):
    build(client, [("OOOOO", fast())])
    before = marks(client)
    assert summary(client, auth)["cars"][0]["not_fully_checked"] is True
    report(client, auth)
    assert marks(client) == before
