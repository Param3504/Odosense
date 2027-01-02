from sqlalchemy import func, select

from shownless import no_period
from app.models import DecisionLog, EnergyEvent, Flag, RetirementNotice
from app.notes import NOTE_REGISTER
from test_notes import report
from test_summary import summary
from test_upload import VEHICLE_HEADER, add_source, add_vehicles, auth, make_owner, post

PLATE = "KA01AA0001"
ODO = "registration,recorded_at,reading_km\n"
TRIPS = "registration,started_at,ended_at,distance_km,source\n"
ENERGY = "registration,occurred_at,event_type,quantity,unit\n"


def scene(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth, "gps", "all_movement")
    post(client, auth, "odometer", ODO + "".join(f"{PLATE},2026-11-{d:02d}T20:00:00,{1000 + 100 * d}\n" for d in range(1, 5)))
    post(client, auth, "trips", TRIPS + "".join(f"{PLATE},2026-11-{d:02d}T09:00:00,2026-11-{d:02d}T11:00:00,100,gps\n" for d in range(1, 5)))
    car = client.get("/vehicles", headers=auth).json()[0]["id"]
    assert client.post(f"/vehicles/{car}/retire", json={"retired_on": "2026-11-04"}, headers=auth).status_code == 200
    return car


def later(client, auth):
    post(client, auth, "energy", ENERGY + f"{PLATE},2026-11-06T10:00:00,refuel,30,litre\n{PLATE},2026-11-07T10:00:00,refuel,12,litre\n")
    post(client, auth, "trips", TRIPS + f"{PLATE},2026-11-06T09:00:00,2026-11-06T11:00:00,64.5,gps\n")


def block(client, auth):
    return report(client, auth)["checks"]["after_retirement"]


def head(client, auth):
    return report(client, auth)["headline"]["after_retirement"]


def log(client):
    with client.session_factory() as s:
        return list(s.scalars(select(DecisionLog).where(DecisionLog.kind.like("retirement_%")).order_by(DecisionLog.id)))


def undo(client, auth, car, note=None):
    if note is None:
        return client.delete(f"/vehicles/{car}/retire", headers=auth)
    return client.request("DELETE", f"/vehicles/{car}/retire", json={"note": note}, headers=auth)


def test_bn1_a_retired_car_with_later_rows_is_listed_with_counts_and_named_on_the_headline(client, auth):
    car = scene(client, auth)
    later(client, auth)
    item = block(client, auth)["cars"][0]
    assert item["vehicle_id"] == car and item["fills"] == 2 and item["fill_quantity"] == {"litre": 42}
    assert item["trips"] == 1 and item["trip_km"] == 64.5 and item["readings"] == 0
    assert (item["first_day"], item["last_day"]) == ("2026-11-06", "2026-11-07") and item["ignored"] is False
    assert item["text"] == (
        f"{PLATE} was retired on 2026-11-04; since then 2 fills (42 litre), 1 trips (64.5 km) and 0 readings "
        "dated 2026-11-06 to 2026-11-07 were loaded and are not judged. If the car is still on the road, "
        "record that it is not retired."
    )
    assert head(client, auth)["cars"] == [PLATE] and PLATE in head(client, auth)["text"]
    assert all(not c["flags"] for c in report(client, auth)["cars"] if c["vehicle_id"] == car)
    assert all("retired" not in line for c in summary(client, auth)["cars"] for line in c["caveat_lines"])
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Flag).where(Flag.vehicle_id == car, Flag.status == "open")) == 0


def test_bn2_unretire_needs_a_note_judges_the_rows_and_logs_the_counts(client, auth):
    car = scene(client, auth)
    later(client, auth)
    assert undo(client, auth, car).status_code == 422
    assert undo(client, auth, car, " ").status_code == 422
    assert client.get("/vehicles", headers=auth).json()[0]["retired_on"] == "2026-11-04"
    done = undo(client, auth, car, "still on the road")
    assert done.status_code == 200 and done.json()["retired_on"] is None
    assert block(client, auth)["cars"] == [] and head(client, auth)["cars"] == []
    entry = log(client)[-1]
    assert entry.kind == "retirement_reopened" and entry.choice == "unretired" and entry.leaves_evidence_out is False
    assert entry.effect["text"] == "2 fills (42 litre), 1 trips and 0 readings dated after 2026-11-04 are now judged"
    assert entry.note == "still on the road"
    days = client.get(f"/vehicles/{car}/days", headers=auth).json()["days"]
    assert max(d["day"] for d in days) >= "2026-11-06"
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyEvent)) == 2


def test_bn3_unretire_at_the_cap_is_refused_and_changes_nothing(client, auth):
    rows = [f"KA{i:02d}ZZ{i * 111:04d},Dzire,petrol,18,km/l" for i in range(1, 11)]
    post(client, auth, "vehicles", VEHICLE_HEADER + "\n".join(rows) + "\n")
    first = client.get("/vehicles", headers=auth).json()[0]
    client.post(f"/vehicles/{first['id']}/retire", json={"retired_on": "2026-11-01"}, headers=auth)
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA99XX9999,Dzire,petrol,18,km/l\n")
    post(client, auth, "energy", ENERGY + f"{first['registration']},2026-11-06T10:00:00,refuel,30,litre\n")
    response = undo(client, auth, first["id"], "back")
    assert response.status_code == 409 and response.json()["detail"]["sentence"] == "Fleet limit of 10 cars reached. Nothing was changed."
    assert client.get("/vehicles", headers=auth).json()[0]["retired_on"] == "2026-11-01"
    assert log(client) == []


def test_bn4_ignore_needs_a_note_hides_the_item_and_new_rows_bring_it_back(client, auth):
    car = scene(client, auth)
    later(client, auth)
    path = f"/vehicles/{car}/retirement-ignore"
    assert client.post(path, json={"note": ""}, headers=auth).status_code == 422
    assert client.post(path, json={}, headers=auth).status_code == 422
    done = client.post(path, json={"note": "sold, files are late"}, headers=auth)
    assert done.status_code == 200 and done.json()["rows_at_decision"] == 3
    assert block(client, auth)["cars"] == [] and head(client, auth)["cars"] == []
    entry = log(client)[-1]
    assert entry.kind == "retirement_ignored" and entry.choice == "ignored" and entry.leaves_evidence_out is True
    assert client.post(path, json={"note": "again"}, headers=auth).status_code == 409
    post(client, auth, "energy", ENERGY + f"{PLATE},2026-11-08T10:00:00,refuel,20,litre\n")
    item = block(client, auth)["cars"][0]
    assert item["ignored"] is True and item["new_rows_since_ignore"] == 1 and item["fills"] == 3
    decided = entry.decided_at.date().isoformat()
    assert item["text"].endswith(f" 1 new rows since you ignored it on {decided}.")
    assert head(client, auth)["cars"] == [PLATE]


def test_bn5_reversing_an_ignore_needs_a_note_and_brings_the_item_back(client, auth):
    car = scene(client, auth)
    later(client, auth)
    client.post(f"/vehicles/{car}/retirement-ignore", json={"note": "late files"}, headers=auth)
    path = f"/vehicles/{car}/retirement-ignore/reverse"
    assert client.post(path, json={"note": " "}, headers=auth).status_code == 422
    done = client.post(path, json={"note": "check again"}, headers=auth)
    assert done.status_code == 200 and done.json()["reversed_at"] is not None
    assert block(client, auth)["cars"][0]["ignored"] is False
    entries = log(client)
    assert [e.choice for e in entries] == ["ignored", "reversed"] and entries[1].reverses_id == entries[0].id
    assert client.post(path, json={"note": "again"}, headers=auth).status_code == 409
    again = client.post(f"/vehicles/{car}/retirement-ignore", json={"note": "late files"}, headers=auth)
    assert again.status_code == 200 and block(client, auth)["cars"] == []


def test_bn6_a_row_dated_in_the_future_is_not_counted_here(client, auth):
    scene(client, auth)
    post(client, auth, "energy", ENERGY + f"{PLATE},2027-02-01T10:00:00,refuel,30,litre\n")
    assert block(client, auth)["cars"] == []


def test_bn7_a_car_retired_with_no_later_rows_has_no_item_and_unretires_without_a_note(client, auth):
    car = scene(client, auth)
    assert block(client, auth)["cars"] == [] and no_period(head(client, auth)) == {"cars": [], "text": ""}
    assert client.post(f"/vehicles/{car}/retirement-ignore", json={"note": "x"}, headers=auth).status_code == 409
    done = undo(client, auth, car)
    assert done.status_code == 200
    entry = log(client)[-1]
    assert entry.choice == "unretired" and entry.effect["rows"] == 0 and entry.note is None


def test_bn8_owners_are_separate_reads_write_nothing_and_the_register_lists_it(client, auth):
    car = scene(client, auth)
    later(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    assert block(client, other)["cars"] == []
    assert client.post(f"/vehicles/{car}/retirement-ignore", json={"note": "x"}, headers=other).status_code == 404
    assert client.post(f"/vehicles/{car}/retirement-ignore/reverse", json={"note": "x"}, headers=other).status_code == 404
    assert undo(client, other, car, "x").status_code == 404
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (RetirementNotice, DecisionLog)]
    report(client, auth)
    with client.session_factory() as s:
        assert before == [s.scalar(select(func.count()).select_from(t)) for t in (RetirementNotice, DecisionLog)]
    assert any(e["kind"] == "after_retirement" for e in NOTE_REGISTER)


def test_bn9_unretire_with_rows_after_the_date_and_no_body_is_422_and_stays_retired(client, auth):
    car = scene(client, auth)
    later(client, auth)
    response = client.delete(f"/vehicles/{car}/retire", headers=auth)
    assert response.status_code == 422 and response.json()["detail"]["sentence"] == "A note is required: say why. Nothing was changed."
    assert client.get("/vehicles", headers=auth).json()[0]["retired_on"] == "2026-11-04"
