import json
from datetime import date, datetime, timedelta

from sqlalchemy import select

from app.models import Flag, FlagHistory, GpsTrip
from app.services import flag_history
from app.services.rebuild import rebuild_with_summary
from test_flagging import add_pattern, run_rebuild, seed_car, stored_flags
from test_report import report
from test_upload import auth, make_owner


def trip_on(session, day):
    return session.scalars(select(GpsTrip).where(GpsTrip.started_at == datetime(2026, 11, day, 8))).one()


def raise_and_return(session, owner, car, rounds=1, letters="OGGGO"):
    add_pattern(session, owner, car, letters)
    run_rebuild(session, owner, car)
    trip = trip_on(session, 3)
    original = trip.distance_km
    when = datetime(2026, 12, 2, 9)
    for _ in range(rounds):
        trip.distance_km = 100
        run_rebuild(session, owner, car, when)
        when += timedelta(days=1)
        trip.distance_km = original
        run_rebuild(session, owner, car, when)
        when += timedelta(days=1)
    return trip, original, when


def history(session, flag):
    return [
        (h.event, h.reason)
        for h in session.scalars(select(FlagHistory).where(FlagHistory.flag_id == flag.id).order_by(FlagHistory.id))
    ]


def test_bx1_a_flag_withdrawn_by_a_late_reading_and_restored_is_the_same_flag(session):
    owner, car = seed_car(session)
    raise_and_return(session, owner, car)
    flags = stored_flags(session)
    assert len(flags) == 1
    flag = flags[0]
    assert flag.status in ("open", "ended") and flag.withdrawn_at is None and flag.withdrawn_reason is None
    assert history(session, flag) == [("raised", None), ("withdrawn", "data_changed"), ("raised_again", "data_changed")]
    shown = flag_history.summaries(session, [flag])[flag.id]
    assert shown["raised_times"] == 2
    assert shown["returned_text"].startswith("raised again, 2 times since 2026-12-01; withdrawn on 2026-12-02: ")


def test_bx2_a_checked_flag_keeps_its_note_and_the_growth_rule_still_follows_it(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "OGGGO")
    run_rebuild(session, owner, car)
    flag = stored_flags(session)[0]
    flag.checked_at = datetime(2026, 12, 1, 12)
    flag.checked_note = "asked the driver's manager"
    flag.checked_through = flag.last_as_of
    flag.checked_unexplained_km = flag.unexplained_km
    session.commit()
    trip = trip_on(session, 3)
    original = trip.distance_km
    trip.distance_km = 100
    run_rebuild(session, owner, car, datetime(2026, 12, 3, 9))
    assert stored_flags(session)[0].status == "withdrawn"
    trip.distance_km = original
    run_rebuild(session, owner, car, datetime(2026, 12, 4, 9))
    flags = stored_flags(session)
    assert len(flags) == 1 and flags[0].id == flag.id
    assert flags[0].checked_note == "asked the driver's manager" and flags[0].checked_through is not None
    assert "earlier note: asked the driver's manager" in flag_history.summaries(session, flags)[flag.id]["returned_text"]


def test_bx3_a_merged_withdrawn_flag_is_not_reopened_and_a_reviewed_one_neither(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "GGGOOOOOGGG")
    run_rebuild(session, owner, car)
    for trip in session.scalars(select(GpsTrip)):
        if date(2026, 11, 4) <= trip.started_at.date() <= date(2026, 11, 8):
            trip.distance_km = 88
    run_rebuild(session, owner, car, datetime(2026, 12, 2, 9))
    kept, other = stored_flags(session)
    assert other.status == "withdrawn" and other.withdrawn_reason == "merged"
    for trip in session.scalars(select(GpsTrip)):
        if date(2026, 11, 4) <= trip.started_at.date() <= date(2026, 11, 8):
            trip.distance_km = 100
    run_rebuild(session, owner, car, datetime(2026, 12, 3, 9))
    flags = stored_flags(session)
    merged = next(f for f in flags if f.id == other.id)
    assert merged.status == "withdrawn" and merged.withdrawn_reason == "merged"
    assert all(h[0] != "raised_again" for h in history(session, merged))
    assert len(flags) >= 2


def test_bx4_two_withdrawals_and_two_returns_are_three_times_and_the_last_five_show(session):
    owner, car = seed_car(session)
    raise_and_return(session, owner, car, rounds=2)
    flag = stored_flags(session)[0]
    assert len(stored_flags(session)) == 1
    shown = flag_history.summaries(session, [flag])[flag.id]
    assert shown["raised_times"] == 3
    assert len(shown["history"]) == 5 and shown["history_earlier"] == 0
    assert [h["event"] for h in shown["history"]] == ["raised", "withdrawn", "raised_again", "withdrawn", "raised_again"]
    raise_and_return_again(session, owner, car, flag)
    again = flag_history.summaries(session, [flag])[flag.id]
    assert again["raised_times"] == 4 and len(again["history"]) == 5 and again["history_earlier"] == 2


def raise_and_return_again(session, owner, car, flag):
    trip = trip_on(session, 3)
    original = trip.distance_km
    trip.distance_km = 100
    run_rebuild(session, owner, car, datetime(2026, 12, 20, 9))
    trip.distance_km = original
    run_rebuild(session, owner, car, datetime(2026, 12, 21, 9))


def test_bx5_the_headline_and_waiting_counts_list_a_returning_flag_once(client, auth):
    from test_report import NOW, build

    (car_id,) = build(client, ["OGGGO"])
    before = report(client, auth, end="2026-11-05")
    assert before["cars_flagged"] == 1
    with client.session_factory() as s:
        trip = s.scalars(select(GpsTrip)).all()[2]
        original = trip.distance_km
        trip.distance_km = 100
        s.commit()
    client.post("/rebuild", headers=auth)
    with client.session_factory() as s:
        trip = s.scalars(select(GpsTrip)).all()[2]
        trip.distance_km = original
        s.commit()
    client.post("/rebuild", headers=auth)
    after = report(client, auth, end="2026-11-05")
    assert after["cars_flagged"] == 1
    car = next(c for c in after["cars"] if c["vehicle_id"] == car_id)
    assert len(car["flags"]) == 1 and car["flags"][0]["raised_times"] == 2
    assert len(car["withdrawn"]) == 0


def test_bx6_a_flag_withdrawn_longer_ago_than_the_close_days_is_a_new_flag(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "OGGGO")
    run_rebuild(session, owner, car)
    trip_rows = list(session.scalars(select(GpsTrip)))
    for trip in trip_rows:
        trip.distance_km = 100
    run_rebuild(session, owner, car, datetime(2026, 12, 3, 9))
    assert stored_flags(session)[0].status == "withdrawn"
    add_pattern(session, owner, car, "O" * 30 + "GGG", start=date(2026, 12, 20), baseline=False)
    run_rebuild(session, owner, car, datetime(2027, 1, 30, 9))
    flags = stored_flags(session)
    assert len(flags) == 2
    assert flags[0].status == "withdrawn" and flags[1].id != flags[0].id


def test_bx7_a_flag_with_no_history_reads_as_raised_once_and_reads_write_nothing(client, auth):
    from test_report import build

    build(client, ["OGGGO"])
    with client.session_factory() as s:
        s.query(FlagHistory).delete()
        s.commit()
    before = report(client, auth, end="2026-11-05")
    car = next(c for c in before["cars"] if c["flagged"])
    flag = car["flags"][0]
    assert flag["raised_times"] == 1 and flag["history"] == [] and flag["returned_text"] is None
    listed = client.get("/flags", headers=auth).json()
    assert listed[0]["raised_times"] == 1
    with client.session_factory() as s:
        assert s.query(FlagHistory).count() == 0
        snapshot = json.dumps([f.id for f in s.scalars(select(Flag))])
    report(client, auth, end="2026-11-05")
    client.get("/flags", headers=auth)
    with client.session_factory() as s:
        assert s.query(FlagHistory).count() == 0
        assert json.dumps([f.id for f in s.scalars(select(Flag))]) == snapshot


def test_bx8_the_diff_lists_a_returned_flag_as_changed_and_reopened_not_added(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "OGGGO")
    run_rebuild(session, owner, car)
    trip = trip_on(session, 3)
    original = trip.distance_km
    trip.distance_km = 100
    run_rebuild(session, owner, car, datetime(2026, 12, 3, 9))
    trip.distance_km = original
    session.commit()
    result = rebuild_with_summary(session, owner.id, {car.id}, None, datetime(2026, 12, 4, 9), "data_changed")
    session.commit()
    summary = result["summary"]
    assert summary["added"] == [] and summary["withdrawn"] == []
    assert summary["flags_changed"] == 1 and summary["flags_reopened"] == 1
