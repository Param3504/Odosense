from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.models import BaselineConfirmation, DecisionLog, EnergyEvent, Upload, Vehicle
from app.notes import NOTE_REGISTER
from app.routers import vehicles as vehicles_router
from test_report import report
from test_summary import summary
from test_upload import add_vehicles, auth, make_owner, post

PLATE = "KA01AA0001"
HEADER = "registration,occurred_at,event_type,energy_type,quantity,unit\n"


def fills(kind="diesel", unit="litre", count=10, plate=PLATE):
    return HEADER + "".join(
        f"{plate},2026-11-{d + 1:02d}T13:00:00,refuel,{kind},30,{unit}\n" for d in range(count)
    )


def car(client, auth):
    add_vehicles(client, auth)
    return client.get("/vehicles", headers=auth).json()[0]["id"]


def correct(client, auth, vid, **changes):
    body = {"energy_type": "diesel", "efficiency_unit": "km/l", "baseline_efficiency": 16, "note": "entered wrongly"}
    body.update(changes)
    body = {k: v for k, v in body.items() if v is not None}
    return client.post(f"/vehicles/{vid}/type-correction", json=body, headers=auth)


def entries(client):
    with client.session_factory() as s:
        return list(s.scalars(select(DecisionLog).where(DecisionLog.kind == "car_type_corrected")))


def test_bg0_every_refused_fill_keeps_its_own_row_reason(client, auth):
    vid = car(client, auth)
    body = post(client, auth, "energy", fills()).json()
    assert body["rejected"] == 10 and body["loaded"] == 0
    assert all("does not fit vehicle energy type petrol" in i["reason"] for i in body["issues"])


def test_bg1_ten_diesel_fills_on_a_petrol_car_give_one_car_message_and_a_check(client, auth):
    vid = car(client, auth)
    body = post(client, auth, "energy", fills()).json()
    assert body["rejected"] == 10 and len(body["issues"]) == 10
    refusals = body["car_refusals"]
    assert len(refusals) == 1
    item = refusals[0]
    assert item["rows"] == 10 and item["first_line"] == 2 and item["file_says"] == "diesel in litre"
    assert item["car_is"] == "petrol" and item["vehicle_id"] == vid and item["registration"] == PLATE
    assert item["text"] == (
        f"All 10 fills for {PLATE} were refused: the file says diesel in litre, the car is recorded as petrol. "
        f"If the car record is wrong, correct it (POST /vehicles/{vid}/type-correction) and upload again. "
        "First refused line: 2."
    )
    block = report(client, auth)["checks"]["car_type_refused"]
    assert [c["vehicle_id"] for c in block["cars"]] == [vid]
    row = block["cars"][0]
    assert row["rows"] == 10 and row["upload_id"] == body["upload_id"] and row["text"] == item["text"]
    assert f"/vehicles/{vid}/type-correction" in block["text"]
    waiting = report(client, auth)["headline"]["waiting_for_you"]
    assert {"kind": "car_type_refused", "count": 1} in waiting["items"]
    with client.session_factory() as s:
        assert s.get(Upload, body["upload_id"]).car_refusals == refusals


def test_bg2_a_kg_file_for_a_petrol_car_says_cng_in_kg(client, auth):
    car(client, auth)
    body = post(client, auth, "energy", fills("cng", "kg", 3)).json()
    assert body["car_refusals"][0]["file_says"] == "cng in kg" and body["car_refusals"][0]["rows"] == 3


def test_bg3_eight_of_ten_refused_and_two_loaded_gives_no_car_message(client, auth):
    car(client, auth)
    mixed = HEADER + "".join(
        f"{PLATE},2026-11-{d + 1:02d}T13:00:00,refuel,{'petrol' if d < 2 else 'diesel'},30,litre\n"
        for d in range(10)
    )
    body = post(client, auth, "energy", mixed).json()
    assert body["rejected"] == 8 and body["loaded"] == 2 and body["car_refusals"] == []
    assert report(client, auth)["checks"]["car_type_refused"]["cars"] == []


def test_bg4_one_refused_fill_gets_the_row_message_only(client, auth):
    car(client, auth)
    body = post(client, auth, "energy", fills(count=1)).json()
    assert body["rejected"] == 1 and body["car_refusals"] == []
    assert report(client, auth)["checks"]["car_type_refused"]["cars"] == []


def test_bg5_a_correction_with_a_note_changes_the_car_and_a_new_upload_loads(client, auth):
    vid = car(client, auth)
    post(client, auth, "energy", fills())
    blank = correct(client, auth, vid, note="  ")
    assert blank.status_code == 422 and client.get("/vehicles", headers=auth).json()[0]["energy_type"] == "petrol"
    assert correct(client, auth, vid, note=None).status_code == 422
    done = correct(client, auth, vid)
    assert done.status_code == 200
    changed = done.json()
    assert changed["energy_type"] == "diesel" and changed["efficiency_unit"] == "km/l"
    assert changed["baseline_efficiency"] == 16 and changed["energy_unit"] == "litre"
    logged = entries(client)
    assert len(logged) == 1
    entry = logged[0]
    assert entry.choice == "corrected" and entry.note == "entered wrongly" and entry.leaves_evidence_out is False
    assert entry.effect["before"]["energy_type"] == "petrol" and entry.effect["after"]["energy_type"] == "diesel"
    assert "flags_added" in entry.effect and "flags_withdrawn" in entry.effect
    again = post(client, auth, "energy", fills()).json()
    assert again["loaded"] == 10 and again["car_refusals"] == []
    assert report(client, auth)["checks"]["car_type_refused"]["cars"] == []
    assert correct(client, auth, vid, energy_type="petrol").status_code == 422


def test_bg6_a_car_with_a_loaded_fill_is_refused_with_the_conversion_path(client, auth):
    vid = car(client, auth)
    assert post(client, auth, "energy", fills("petrol", count=1)).json()["loaded"] == 1
    refused = correct(client, auth, vid)
    assert refused.status_code == 422 and "record an energy type change" in refused.json()["detail"]["sentence"]
    assert client.get("/vehicles", headers=auth).json()[0]["energy_type"] == "petrol"
    assert entries(client) == []


def test_bg7_a_car_with_a_baseline_confirmation_is_refused(client, auth):
    vid = car(client, auth)
    with client.session_factory() as s:
        owner_id = s.get(Vehicle, vid).owner_id
        s.add(
            BaselineConfirmation(
                owner_id=owner_id, vehicle_id=vid, own_efficiency=15.0, efficiency_unit="km/l", confirmed_at=datetime(2026, 11, 1)
            )
        )
        s.commit()
    refused = correct(client, auth, vid)
    assert refused.status_code == 422 and "remove it first" in refused.json()["detail"]["sentence"]
    assert entries(client) == []


def test_bg8_hybrid_either_way_and_a_wrong_unit_are_refused(client, auth):
    vid = car(client, auth)
    assert client.post(
        f"/vehicles/{vid}/type-correction",
        json={"energy_type": "hybrid", "efficiency_unit": "km/l", "baseline_efficiency": 16, "note": "x"},
        headers=auth,
    ).status_code == 422
    assert correct(client, auth, vid, energy_type="cng", efficiency_unit="km/l").status_code == 422
    assert correct(client, auth, vid, baseline_efficiency=0).status_code == 422
    assert client.post(
        f"/vehicles/{vid}/type-correction",
        json={"energy_type": "diesel", "efficiency_unit": "km/l", "baseline_efficiency": 16, "note": "x", "extra": 1},
        headers=auth,
    ).status_code == 422
    with client.session_factory() as s:
        s.get(Vehicle, vid).energy_type = "hybrid"
        s.commit()
    assert correct(client, auth, vid).status_code == 422
    assert entries(client) == []


def test_bg9_capacity_is_cleared_unless_given(client, auth):
    vid = car(client, auth)
    assert client.patch(f"/vehicles/{vid}", json={"capacity_qty": 40}, headers=auth).status_code == 200
    done = correct(client, auth, vid).json()
    assert done["capacity_qty"] is None
    assert entries(client)[0].effect["capacity_given"] is False
    assert "capacity cleared (not given)" in entries(client)[0].effect["text"]
    assert correct(client, auth, vid, energy_type="cng", efficiency_unit="km/kg", capacity_qty=12).json()["capacity_qty"] == 12
    last = entries(client)[-1]
    assert last.effect["capacity_given"] is True and "capacity 12 kg" in last.effect["text"]


def test_bg10_a_rebuild_failure_stores_nothing(client, auth, monkeypatch):
    vid = car(client, auth)

    def boom(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(vehicles_router, "rebuild_with_summary", boom)
    assert correct(client, auth, vid).status_code == 500
    assert client.get("/vehicles", headers=auth).json()[0]["energy_type"] == "petrol"
    assert entries(client) == []


def test_bg11_owners_are_separate_reads_write_nothing_and_the_register_lists_the_kind(client, auth):
    vid = car(client, auth)
    post(client, auth, "energy", fills())
    other = make_owner(client, "B Cabs", "token-b")
    assert correct(client, other, vid).status_code == 404
    assert report(client, other)["checks"]["car_type_refused"] == {"cars": [], "text": ""}
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (Upload, DecisionLog, EnergyEvent)]
    report(client, auth)
    summary(client, auth)
    with client.session_factory() as s:
        assert [s.scalar(select(func.count()).select_from(t)) for t in (Upload, DecisionLog, EnergyEvent)] == before
    assert "car_type_refused" in {e["kind"] for e in NOTE_REGISTER}
