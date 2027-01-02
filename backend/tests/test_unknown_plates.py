from sqlalchemy import func, select

from app.models import DecisionLog, EnergyEvent, UnknownPlate, UploadRejection, Vehicle
from app.notes import NOTE_REGISTER
from test_notes import report
from test_upload import add_vehicles, auth, make_owner, post

PLATE = "KA01AA0001"
STRANGER = "ZZ99ZZ9999"
ENERGY = "registration,occurred_at,event_type,quantity,unit\n"
CAR = {"model": "Tiago", "energy_type": "petrol", "baseline_efficiency": 18, "efficiency_unit": "km/l"}


def fill(plate=STRANGER, day=1, quantity=40, unit="litre"):
    return f"{plate},2026-11-{day:02d}T09:00:00,refuel,{quantity},{unit}\n"


def plates(client):
    with client.session_factory() as s:
        return list(s.scalars(select(UnknownPlate).order_by(UnknownPlate.id)))


def block(client, auth):
    return report(client, auth)["checks"]["unknown_plates"]


def waiting(client, auth):
    return {i["kind"]: i["count"] for i in report(client, auth)["headline"]["waiting_for_you"]["items"]}


def entries(client):
    with client.session_factory() as s:
        return list(s.scalars(select(DecisionLog).where(DecisionLog.kind == "unknown_plate_decided").order_by(DecisionLog.id)))


def test_bm1_a_fill_for_a_plate_that_is_no_car_is_listed_with_its_litres_and_waits(client, auth):
    add_vehicles(client, auth)
    body = post(client, auth, "energy", ENERGY + fill()).json()
    assert body["rejected"] == 1 and body["loaded"] == 0
    rows = plates(client)
    assert len(rows) == 1 and rows[0].plate == STRANGER and rows[0].state == "open" and rows[0].reopened is False
    with client.session_factory() as s:
        rejection = s.scalars(select(UploadRejection)).one()
        assert rejection.code == "unknown_registration" and rejection.unknown_plate_id == rows[0].id
        assert s.scalar(select(func.count()).select_from(EnergyEvent)) == 0
    item = block(client, auth)["items"][0]
    assert item["rows"] == 1 and item["quantity"] == {"litre": 40} and item["state"] == "open"
    assert item["text"] == (
        f"Fills on {STRANGER}, which is not a car in your fleet: 1 rows, 40 litre, 2026-11-01 to 2026-11-01. "
        "They were not loaded. Add it as a car or say it is not yours."
    )
    assert waiting(client, auth)["unknown_plates"] == 1
    assert item["waiting_days"] == 0


def test_bm2_two_uploads_for_one_plate_make_one_plate_and_one_waiting_item(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "energy", ENERGY + fill(day=1))
    post(client, auth, "energy", ENERGY + fill(day=2, quantity=25))
    assert len(plates(client)) == 1
    item = block(client, auth)["items"][0]
    assert item["rows"] == 2 and item["quantity"] == {"litre": 65} and len(item["upload_ids"]) == 2
    assert waiting(client, auth)["unknown_plates"] == 1


def test_bm3_a_plate_one_edit_from_a_car_is_held_and_not_listed_here(client, auth):
    add_vehicles(client, auth)
    body = post(client, auth, "energy", ENERGY + fill(plate="KA01AA0002")).json()
    assert body["held"] == 1 and body["rejected"] == 0
    assert plates(client) == [] and block(client, auth)["items"] == []
    assert "unknown_plates" not in waiting(client, auth)


def test_bm4_add_car_respects_the_cap_then_loads_on_the_same_file_again(client, auth):
    rows = tuple(f"{c}{i}AA{i}0{i}0{i},M,petrol,18,km/l" for i, c in enumerate("ABCDEFGHI", start=1))
    add_vehicles(client, auth, rows=rows + (f"{PLATE},Dzire,petrol,18,km/l",))
    post(client, auth, "energy", ENERGY + fill())
    plate_id = plates(client)[0].id
    refused = client.post(f"/unknown-plates/{plate_id}/add-car", json=CAR, headers=auth)
    assert refused.status_code == 409 and refused.json()["detail"]["sentence"] == "Fleet limit of 10 cars reached. Nothing was changed."
    assert plates(client)[0].state == "open" and entries(client) == []
    other = make_owner(client, "B Cabs", "token-b")
    add_vehicles(client, other)
    post(client, other, "energy", ENERGY + fill())
    bplate = next(p for p in plates(client) if p.owner_id != plates(client)[0].owner_id)
    assert client.post(f"/unknown-plates/{plate_id}/add-car", json=CAR, headers=other).status_code == 404
    done = client.post(f"/unknown-plates/{bplate.id}/add-car", json=CAR, headers=other)
    assert done.status_code == 200 and done.json()["state"] == "added" and done.json()["vehicle_id"] is not None
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Vehicle).where(Vehicle.registration == STRANGER)) == 1
    log = entries(client)
    assert len(log) == 1 and log[0].choice == "added" and log[0].leaves_evidence_out is False
    assert "upload the same file again" in log[0].effect["text"]
    item = block(client, other)["items"][0]
    assert item["state"] == "added" and "were not loaded; upload the same file again" in item["text"]
    assert "unknown_plates" not in waiting(client, other)
    again = post(client, other, "energy", ENERGY + fill()).json()
    assert again["loaded"] == 1 and again["rejected"] == 0
    with client.session_factory() as s:
        mine = s.scalars(select(UploadRejection).where(UploadRejection.unknown_plate_id == bplate.id))
        assert {r.state for r in mine} == {"cleared"}
    assert block(client, other)["items"][0]["rows"] == 0


def test_bm5_ignore_needs_a_note_and_leaves_the_headline_line(client, auth):
    add_vehicles(client, auth)
    text = ENERGY + "".join(fill(day=d, quantity=20) for d in range(1, 8))
    text += "".join(fill(plate=PLATE, day=d, quantity=20) for d in range(8, 28))
    post(client, auth, "energy", text)
    plate_id = plates(client)[0].id
    assert report(client, auth)["headline"]["rejected_rows"]["items"][0]["open"] == 7
    assert client.post(f"/unknown-plates/{plate_id}/ignore", json={"note": " "}, headers=auth).status_code == 422
    assert client.post(f"/unknown-plates/{plate_id}/ignore", json={}, headers=auth).status_code == 422
    done = client.post(f"/unknown-plates/{plate_id}/ignore", json={"note": "not our car"}, headers=auth)
    assert done.status_code == 200 and done.json()["state"] == "ignored"
    assert "unknown_plates" not in waiting(client, auth)
    entry = entries(client)[-1]
    assert entry.choice == "ignored" and entry.leaves_evidence_out is True and entry.note == "not our car"
    assert entry.effect["text"] == f"7 fills, 140 litre on {STRANGER}, not in the fleet, left unloaded"
    assert report(client, auth)["headline"]["rejected_rows"]["items"] == []
    uploads = report(client, auth)["checks"]["recent_uploads"]
    assert uploads[0]["rejections"]["open"] == 7


def test_bm6_a_new_fill_for_an_ignored_plate_reopens_it_and_a_repeat_does_not(client, auth):
    add_vehicles(client, auth)
    first = ENERGY + fill(day=1)
    post(client, auth, "energy", first)
    plate_id = plates(client)[0].id
    client.post(f"/unknown-plates/{plate_id}/ignore", json={"note": "not ours"}, headers=auth)
    post(client, auth, "energy", first)
    assert plates(client)[0].reopened is False and "unknown_plates" not in waiting(client, auth)
    post(client, auth, "energy", ENERGY + fill(day=9, quantity=30))
    assert plates(client)[0].reopened is True and plates(client)[0].state == "ignored"
    assert waiting(client, auth)["unknown_plates"] == 1
    item = block(client, auth)["items"][0]
    decided = plates(client)[0].decided_at.date().isoformat()
    assert item["text"] == f"You marked this not ours on {decided}; 1 more rows, 30 litre, have come since."
    assert report(client, auth)["headline"]["rejected_rows"]["items"] == []


def test_bm7_reverse_needs_a_note_reopens_the_plate_and_links_the_entry(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "energy", ENERGY + fill())
    plate_id = plates(client)[0].id
    assert client.post(f"/unknown-plates/{plate_id}/reverse", json={"note": "x"}, headers=auth).status_code == 409
    client.post(f"/unknown-plates/{plate_id}/ignore", json={"note": "not ours"}, headers=auth)
    assert client.post(f"/unknown-plates/{plate_id}/reverse", json={"note": ""}, headers=auth).status_code == 422
    done = client.post(f"/unknown-plates/{plate_id}/reverse", json={"note": "it is ours"}, headers=auth)
    assert done.status_code == 200 and done.json()["state"] == "open"
    log = entries(client)
    assert [e.choice for e in log] == ["ignored", "reversed"] and log[1].reverses_id == log[0].id
    assert waiting(client, auth)["unknown_plates"] == 1


def test_bm8_owners_are_separate_reads_write_nothing_and_units_are_never_summed(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "energy", ENERGY + fill(quantity=40) + fill(day=2, quantity=12, unit="kg"))
    item = block(client, auth)["items"][0]
    assert item["quantity"] == {"litre": 40, "kg": 12} and "52" not in item["text"]
    other = make_owner(client, "B Cabs", "token-b")
    assert block(client, other)["items"] == []
    plate_id = plates(client)[0].id
    assert client.post(f"/unknown-plates/{plate_id}/ignore", json={"note": "x"}, headers=other).status_code == 404
    assert client.post(f"/unknown-plates/{plate_id}/reverse", json={"note": "x"}, headers=other).status_code == 404
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (UnknownPlate, DecisionLog, UploadRejection)]
    report(client, auth)
    with client.session_factory() as s:
        after = [s.scalar(select(func.count()).select_from(t)) for t in (UnknownPlate, DecisionLog, UploadRejection)]
    assert before == after
    assert any(e["kind"] == "unknown_plate" for e in NOTE_REGISTER)


def test_bm9_trips_and_odometer_files_with_an_unknown_plate_are_recorded_only_by_the_rejection_record(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "odometer", f"registration,recorded_at,reading_km\n{STRANGER},2026-11-01T20:00:00,1000\n")
    assert plates(client) == [] and block(client, auth)["items"] == []
    with client.session_factory() as s:
        assert s.scalars(select(UploadRejection)).one().code == "unknown_registration"
