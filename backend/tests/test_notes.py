import json
from datetime import datetime

from sqlalchemy import func, select

from app.models import (
    EnergyEvent,
    EnergyEventResult,
    Flag,
    OdometerReading,
    Owner,
    RegistrationMatch,
    Vehicle,
)
from app.notes import NON_NOTE_KEYS, NOTE_REGISTER
from app.services.rebuild import rebuild
from test_energy import add_event, i4_car
from test_fill_time import scene
from test_flagging import numbers
from test_matches import CAR, NEAR, trips_file, vehicle_row
from test_report import build, report
from test_upload import add_source, add_vehicles, auth, make_owner, post


def big_fill(session, owner, car):
    car.capacity_qty = 40
    add_event(session, owner, car, datetime(2026, 11, 1, 20), 30, odo=1100)
    add_event(session, owner, car, datetime(2026, 11, 2, 20), 90, odo=1200)


def fill_id(client, quantity=90):
    with client.session_factory() as s:
        return s.scalars(select(EnergyEvent).where(EnergyEvent.quantity == quantity)).one().id


def test_ac1_an_over_capacity_fill_with_no_flag_is_listed_and_leaves_after_a_review(client, auth):
    build(client, [("OOOO", big_fill)])
    body = report(client, auth)
    rows = body["checks"]["fills_held"]
    assert len(rows) == 1
    row = rows[0]
    assert row["quantity"] == 90 and row["unit"] == "litre" and row["capacity_qty"] == 40
    assert row["reason"] == "over_capacity" and row["energy_type"] == "petrol"
    assert numbers(row["text"]) >= {90.0, 40.0}
    allowed = {90.0, 40.0, 2026.0, 11.0, 2.0, 20.0, 0.0}
    assert numbers(row["text"]) <= allowed
    ok = client.post(f"/energy-events/{row['event_id']}/review", json={"status": "confirmed"}, headers=auth)
    assert ok.status_code == 200
    assert report(client, auth)["checks"]["fills_held"] == []


def test_ac1_a_corrected_fill_leaves_the_list(client, auth):
    build(client, [("OOOO", big_fill)])
    event = report(client, auth)["checks"]["fills_held"][0]["event_id"]
    ok = client.post(
        f"/energy-events/{event}/review", json={"status": "corrected", "corrected_quantity": 35, "note": "checked"}, headers=auth
    )
    assert ok.status_code == 200
    assert report(client, auth)["checks"]["fills_held"] == []


def pending_match(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    add_source(client, auth)
    post(client, auth, "trips", trips_file(NEAR))


def test_ac2_a_pending_registration_match_is_listed_and_leaves_after_a_decision(client, auth):
    pending_match(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    rows = report(client, auth)["checks"]["registration_matches_held"]
    assert len(rows) == 1
    row = rows[0]
    assert row["incoming_registration"] == NEAR and row["candidate_registration"] == CAR
    assert row["rows_held"] == 1 and row["created_at"]
    assert "not loaded" in row["text"] and "upload the file again" in row["text"]
    assert numbers(row["text"]) >= {1.0}
    assert report(client, other)["checks"]["registration_matches_held"] == []
    done = client.post(f"/registration-matches/{row['match_id']}", json={"decision": "different_car"}, headers=auth)
    assert done.status_code == 200
    assert report(client, auth)["checks"]["registration_matches_held"] == []


def test_ac2_all_different_cars_clears_the_list(client, auth):
    pending_match(client, auth)
    done = client.post("/registration-matches/decide", json={"decision": "different_car"}, headers=auth)
    assert done.status_code == 200
    assert report(client, auth)["checks"]["registration_matches_held"] == []


def test_ac3_a_checked_flag_carries_the_owners_note(client, auth):
    build(client, ["OOO", "GGGGGG"])
    first = report(client, auth)
    flag = next(f for c in first["cars"] for f in c["flags"])
    assert flag["status"] == "open" and flag["checked_at"] is None and flag["checked_note"] is None
    done = client.post(f"/flags/{flag['id']}/check", json={"note": "looked at the car"}, headers=auth)
    assert done.status_code == 200
    again = next(f for c in report(client, auth)["cars"] for f in c["flags"] if f["id"] == flag["id"])
    assert again["checked_note"] == "looked at the car" and again["checked_at"]
    assert again["checked_through"] == flag["last_as_of"] and again["status"] == "open"


def test_ac4_waiting_for_you_counts_equal_the_lists(client, auth):
    empty = report(client, auth)["headline"]["waiting_for_you"]
    assert empty == {"total": 0, "items": [], "period_text": "all dates, as of now", "decisions": 0, "text": "0 items, 0 decisions", "ordered": []}
    pending_match(client, auth)
    body = report(client, auth)
    waiting = body["headline"]["waiting_for_you"]
    assert {k: waiting[k] for k in ("total", "items", "period_text")} == {
        "total": 1,
        "items": [{"kind": "registration_matches", "count": 1}],
        "period_text": "all dates, as of now",
    }
    assert waiting["decisions"] == 1 and waiting["text"] == "1 item, 1 decision" and len(waiting["ordered"]) == 1


def test_ac4_every_kind_is_counted_once_from_its_own_list(client, auth):
    from test_trips import fast

    def both(session, owner, car):
        big_fill(session, owner, car)
        fast()(session, owner, car)

    build(client, [("OOOOO", both)])
    pending_match(client, auth)
    body = report(client, auth)
    checks = body["checks"]
    waiting = body["headline"]["waiting_for_you"]
    counts = {i["kind"]: i["count"] for i in waiting["items"]}
    assert counts == {
        "fills_held": len(checks["fills_held"]),
        "registration_matches": len(checks["registration_matches_held"]),
        "trips_undecided": len(checks["implausible_trips"]),
    }
    assert waiting["total"] == sum(counts.values()) == 3
    assert "readings_held" not in counts and "fill_time" not in counts and "fill_odometer" not in counts


def test_ac4_fill_time_and_fill_odometer_notes_are_counted(client, auth):
    scene(client, auth, "10:30:00")
    body = report(client, auth)
    notes = [n for n in body["checks"]["fill_inside_trip"] if n["state"] == "noted"]
    assert len(notes) == 1
    counts = {i["kind"]: i["count"] for i in body["headline"]["waiting_for_you"]["items"]}
    assert counts["fill_time"] == 1
    client.post(f"/energy-events/{notes[0]['event_id']}/time", json={"status": "confirmed"}, headers=auth)
    body = report(client, auth)
    assert "fill_time" not in {i["kind"] for i in body["headline"]["waiting_for_you"]["items"]}
    assert len(body["checks"]["fill_inside_trip"]) == 1


def test_ac4_fill_odometer_conflict_is_counted(client, auth):
    car_id = i4_car(client, baseline=20.0)
    with client.session_factory() as s:
        car = s.get(Vehicle, car_id)
        owner = s.get(Owner, car.owner_id)
        for when, km in ((datetime(2026, 11, 1, 22), 49900), (datetime(2026, 11, 2, 22), 50000), (datetime(2026, 11, 3, 22), 50120)):
            s.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id, recorded_at=when, reading_km=km))
        add_event(s, owner, car, datetime(2026, 11, 2, 8), 30, odo=49950)
        add_event(s, owner, car, datetime(2026, 11, 3, 8), 8, odo=5060)
        s.commit()
        rebuild(s, owner.id, {car.id}, None, datetime(2026, 12, 20, 9), "data_changed")
        s.commit()
    body = report(client, auth)
    assert len(body["checks"]["event_odometer"]) == 1
    counts = {i["kind"]: i["count"] for i in body["headline"]["waiting_for_you"]["items"]}
    assert counts == {"fill_odometer": 1}
    event = body["checks"]["event_odometer"][0]["event_id"]
    done = client.post(f"/energy-events/{event}/odometer", json={"status": "corrected", "reading_km": 50060, "note": "checked"}, headers=auth)
    assert done.status_code == 200


def test_ac5_the_register_matches_the_report_check_keys_in_the_empty_report_too(client, auth):
    keys = {e["checks_key"] for e in NOTE_REGISTER if e["checks_key"] is not None}
    empty = report(client, auth)
    assert set(empty["checks"]) - set(NON_NOTE_KEYS) == keys
    build(client, ["OOO"])
    assert set(report(client, auth)["checks"]) - set(NON_NOTE_KEYS) == keys
    for entry in NOTE_REGISTER:
        assert set(entry) == {"kind", "edge_case", "checks_key", "section", "action"}
    assert len({e["kind"] for e in NOTE_REGISTER}) == len(NOTE_REGISTER)


def test_ac6_a_read_writes_nothing_has_no_driver_and_owners_are_separate(client, auth):
    build(client, [("OOOO", big_fill)])
    other = make_owner(client, "B Cabs", "token-b")
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (EnergyEventResult, Flag, RegistrationMatch)]
    body = report(client, auth)
    with client.session_factory() as s:
        after = [s.scalar(select(func.count()).select_from(t)) for t in (EnergyEventResult, Flag, RegistrationMatch)]
    assert before == after
    assert "driver" not in json.dumps(body).lower()
    mine = report(client, other)
    assert mine["checks"]["fills_held"] == []
    assert mine["headline"]["waiting_for_you"] == {"total": 0, "items": [], "period_text": "all dates, as of now", "decisions": 0, "text": "0 items, 0 decisions", "ordered": []}


def capacity_car(client, auth, corrected=None, status="corrected"):
    build(client, [("OOOO", big_fill_sixty)])
    event = report(client, auth)["checks"]["fills_held"][0]["event_id"]
    body = {"status": status}
    if corrected is not None:
        body["corrected_quantity"] = corrected
        body["note"] = "checked"
    assert client.post(f"/energy-events/{event}/review", json=body, headers=auth).status_code == 200
    return event


def big_fill_sixty(session, owner, car):
    car.capacity_qty = 40
    add_event(session, owner, car, datetime(2026, 11, 1, 20), 30, odo=1100)
    add_event(session, owner, car, datetime(2026, 11, 2, 20), 60, odo=1200)


def held_flags(client, auth):
    return client.get("/flags", params={"kind": "energy_event_held"}, headers=auth).json()


def test_ag2_a_correction_still_over_capacity_stays_listed_and_counted_once(client, auth):
    capacity_car(client, auth, corrected=50)
    body = report(client, auth)
    rows = body["checks"]["fills_held"]
    assert len(rows) == 1 and rows[0]["quantity"] == 50 and "50.00 litre" in rows[0]["text"]
    waiting = body["headline"]["waiting_for_you"]
    assert waiting["items"] == [{"kind": "fills_held", "count": 1}] and waiting["total"] == 1
    assert [f["status"] for f in held_flags(client, auth)] == ["open"]


def test_ag3_a_correction_under_capacity_leaves_the_list_and_withdraws_the_flag(client, auth):
    capacity_car(client, auth, corrected=35)
    assert report(client, auth)["checks"]["fills_held"] == []
    assert [(f["status"], f["withdrawn_reason"]) for f in held_flags(client, auth)] == [("withdrawn", "reviewed")]


def test_ag3_a_confirmed_fill_leaves_the_list_and_withdraws_the_flag(client, auth):
    capacity_car(client, auth, status="confirmed")
    assert report(client, auth)["checks"]["fills_held"] == []
    assert [(f["status"], f["withdrawn_reason"]) for f in held_flags(client, auth)] == [("withdrawn", "reviewed")]
