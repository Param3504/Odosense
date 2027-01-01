import json
from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from app.db import Base
from app.models import DailyReconciliation, Flag, GpsTrip, TripResult, TripReview
from test_flagging import numbers
from test_report import build, report
from test_upload import auth, make_owner

NOON = datetime(2026, 11, 2, 12)


def fast(day=2, hour=10, minutes=20, km=500, source="platform"):
    def extra(session, owner, car):
        start = datetime(2026, 11, day, hour)
        session.add(
            GpsTrip(
                owner_id=owner.id,
                vehicle_id=car.id,
                started_at=start,
                ended_at=start + timedelta(minutes=minutes),
                distance_km=km,
                source=source,
            )
        )

    return extra


def days_of(client, auth, car_id):
    rows = client.get(f"/vehicles/{car_id}/days", headers=auth).json()["days"]
    return {r["day"]: r for r in rows}


def trip_id(client):
    with client.session_factory() as s:
        return s.scalars(select(GpsTrip).where(GpsTrip.distance_km == 500)).one().id


def test_aa1_a_fast_trip_is_stored_listed_and_its_day_is_a_problem_not_a_flag(client, auth):
    ids = build(client, [("OOOOO", fast())])
    body = report(client, auth)
    rows = body["checks"]["implausible_trips"]
    assert len(rows) == 1
    row = rows[0]
    assert row["distance_km"] == 500 and row["speed_kmh"] == 1500.0 and row["state"] == "undecided"
    figures = row["day_figures"]
    assert len(figures) == 1 and figures[0]["day"] == "2026-11-02"
    assert figures[0]["with_trip"]["gps_km"] == 600.0 and figures[0]["without_trip"]["gps_km"] == 100.0
    assert figures[0]["with_trip"]["unexplained_km"] is None
    assert figures[0]["without_trip"]["unexplained_km"] == 0.0
    day = days_of(client, auth, ids[0])["2026-11-02"]
    assert day["state"] == "problem" and day["problem"] == "implausible_trip"
    assert day["counts_for_persistence"] is False and day["unexplained_km"] is None
    assert day["gps_km"] == 100.0
    assert body["cars_flagged"] == 0
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Flag)) == 0
        assert s.scalar(select(func.count()).select_from(GpsTrip)) == 6
    assert numbers(row["text"]) >= {500.0, 1500.0}
    assert body["cars"][0]["trips_undecided"] == 1


def test_aa2_leave_it_out_judges_the_day_without_the_trip_and_keeps_the_row(client, auth):
    ids = build(client, [("OOOOO", fast())])
    done = client.post(f"/trips/{trip_id(client)}/review", json={"status": "excluded", "note": "checked"}, headers=auth)
    assert done.status_code == 200 and done.json()["state"] == "excluded"
    day = days_of(client, auth, ids[0])["2026-11-02"]
    assert day["state"] == "ok" and day["reason"] == "trip_excluded" and day["gps_km"] == 100.0
    assert report(client, auth)["checks"]["implausible_trips"] == []
    with client.session_factory() as s:
        assert s.scalars(select(GpsTrip).where(GpsTrip.distance_km == 500)).one() is not None


def test_aa3_keep_the_trip_is_used_as_is_and_never_held_again(client, auth):
    ids = build(client, [("OOOOO", fast())])
    assert client.post(f"/trips/{trip_id(client)}/review", json={"status": "confirmed"}, headers=auth).status_code == 200
    assert client.post("/rebuild", json={}, headers=auth).status_code in (200, 202)
    day = days_of(client, auth, ids[0])["2026-11-02"]
    assert day["gps_km"] == 600.0 and day["problem"] == "gps_exceeds_odometer"
    assert report(client, auth)["checks"]["implausible_trips"] == []


def test_aa4_slow_long_trip_is_fine_until_the_limit_is_lowered(client, auth):
    build(client, [("OOOOO", fast(hour=4, minutes=720, km=900))])
    assert report(client, auth)["checks"]["implausible_trips"] == []
    bad = client.put("/settings", json={"trip_max_speed_kmh": 59}, headers=auth)
    assert bad.status_code == 422 and "from 60 to 400" in bad.json()["errors"][0]["message"]
    assert client.put("/settings", json={"trip_max_speed_kmh": 401}, headers=auth).status_code == 422
    assert client.put("/settings", json={"trip_max_speed_kmh": 60}, headers=auth).status_code == 200
    rows = [r for r in report(client, auth)["checks"]["implausible_trips"] if r["distance_km"] == 900]
    assert len(rows) == 1 and rows[0]["speed_kmh"] == 75.0


def test_aa5_a_trip_over_midnight_holds_both_days(client, auth):
    ids = build(client, [("OOOOO", fast(day=2, hour=23, minutes=70, km=400))])
    figures = report(client, auth)["checks"]["implausible_trips"][0]["day_figures"]
    assert [f["day"] for f in figures] == ["2026-11-02", "2026-11-03"]
    days = days_of(client, auth, ids[0])
    assert days["2026-11-02"]["problem"] == "implausible_trip"
    assert days["2026-11-03"]["problem"] == "implausible_trip"
    assert days["2026-11-04"]["state"] == "ok"


def test_aa5b_a_trip_after_the_days_last_reading_holds_the_day_whose_window_it_falls_in(client, auth):
    ids = build(client, [("OOOOO", fast(day=2, hour=15))])
    figures = report(client, auth)["checks"]["implausible_trips"][0]["day_figures"]
    assert "2026-11-03" in [f["day"] for f in figures]
    days = days_of(client, auth, ids[0])
    assert days["2026-11-03"]["problem"] == "implausible_trip"


def test_aa6_review_errors(client, auth):
    build(client, [("OOOOO", fast()), "OOO"])
    other = make_owner(client, "B Cabs", "token-b")
    tid = trip_id(client)
    assert client.post(f"/trips/{tid}/review", json={"status": "excluded", "note": "checked"}, headers=other).status_code == 404
    with client.session_factory() as s:
        normal = s.scalars(select(GpsTrip).where(GpsTrip.distance_km == 100)).first().id
    assert client.post(f"/trips/{normal}/review", json={"status": "excluded", "note": "checked"}, headers=auth).status_code == 409
    assert client.post(f"/trips/{tid}/review", json={"status": "maybe"}, headers=auth).status_code == 422
    assert client.post(f"/trips/{tid}/review", json={"status": "excluded", "note": "checked"}, headers=auth).status_code == 200
    again = client.post(f"/trips/{tid}/review", json={"status": "confirmed", "note": "real"}, headers=auth)
    assert again.status_code == 200 and again.json()["state"] == "confirmed"
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(TripReview)) == 1


def test_aa7_the_rule_applies_to_every_source(client, auth):
    from app.models import TripSource

    build(client, [("OOOOO", fast(source="platform"))])
    with client.session_factory() as s:
        owner_id = s.scalars(select(TripSource.owner_id)).first()
        s.add(TripSource(owner_id=owner_id, name="gps_box", coverage="all_movement"))
        s.commit()
    build(client, [("OOOOO", fast(source="gps_box"))])
    rows = report(client, auth)["checks"]["implausible_trips"]
    assert sorted(r["source"] for r in rows) == ["gps_box", "platform"]


def test_aa8_other_days_are_judged_normally_beside_an_undecided_trip(client, auth):
    ids = build(client, [("OOOGGGG", fast(day=2))])
    days = days_of(client, auth, ids[0])
    assert days["2026-11-02"]["problem"] == "implausible_trip"
    assert days["2026-11-04"]["state"] == "gap" and days["2026-11-05"]["state"] == "gap"
    assert days["2026-11-01"]["state"] == "ok"
    kinds = {f["kind"] for c in report(client, auth)["cars"] for f in c["flags"] + c["watch"] + c["held"]}
    assert "distance_persistent" in kinds


def test_aa10_a_read_writes_nothing_and_there_is_no_driver(client, auth):
    build(client, [("OOOOO", fast())])
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (TripResult, TripReview, DailyReconciliation, Flag)]
    body = report(client, auth)
    with client.session_factory() as s:
        after = [s.scalar(select(func.count()).select_from(t)) for t in (TripResult, TripReview, DailyReconciliation, Flag)]
    assert before == after
    assert "driver" not in json.dumps(body).lower()


def test_aa11_the_headline_count_equals_the_list(client, auth):
    ids = build(client, [("OOOOO", fast()), ("OOOOO", fast(day=3)), "OOO"])
    body = report(client, auth)
    head = body["headline"]["trips_undecided"]
    assert head["count"] == len(body["checks"]["implausible_trips"]) == 2
    assert {c["vehicle_id"] for c in head["cars"]} == {ids[0], ids[1]}
    assert report(client, make_owner(client, "B Cabs", "token-b"))["headline"]["trips_undecided"] == {"count": 0, "cars": [], "period_text": "this week"}


def test_ag1_a_trip_inside_a_seven_day_reading_names_every_day_it_holds(client, auth):
    build(client, [("NNNNNNO", fast(day=3))])
    row = report(client, auth)["checks"]["implausible_trips"][0]
    assert (row["held_from"], row["held_to"], row["held_days"]) == ("2026-11-01", "2026-11-07", 7)
    assert "It holds 2026-11-01 to 2026-11-07, 7 days" in row["text"]
    allowed = {float(row["distance_km"]), round(row["speed_kmh"]), float(row["limit_kmh"]), 7.0, 2026.0, 11.0, 1.0, 3.0, 10.0, 20.0, 0.0}
    assert numbers(row["text"]) <= allowed


def test_ag1_a_daily_car_names_one_day(client, auth):
    build(client, [("OOOOO", fast())])
    row = report(client, auth)["checks"]["implausible_trips"][0]
    assert (row["held_from"], row["held_to"], row["held_days"]) == ("2026-11-02", "2026-11-02", 1)
    assert row["text"].endswith("It holds 2026-11-02.")
