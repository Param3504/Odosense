from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.models import DecisionLog, Flag, TripSource, Vehicle
from app.timeutil import now_ist
from test_energy import upload_held_case
from test_report import report
from test_steps import post as record_reset
from test_steps import run, stepped
from test_upload import add_vehicles, auth, make_owner, post


def entries(client, kind=None):
    with client.session_factory() as s:
        query = select(DecisionLog).order_by(DecisionLog.id)
        if kind:
            query = query.where(DecisionLog.kind == kind)
        return list(s.scalars(query))


def patch(client, auth, vid, **body):
    return client.patch(f"/vehicles/{vid}", json=body, headers=auth)


def held_car(client, auth, capacity=40):
    vid = upload_held_case(client, auth)
    assert patch(client, auth, vid, capacity_qty=capacity).status_code == 200
    return vid


def wrap_car(client, auth):
    add_vehicles(client, auth)
    vid = client.get("/vehicles", headers=auth).json()[0]["id"]
    odo = "registration,recorded_at,reading_km\n"
    post(
        client,
        auth,
        "odometer",
        odo + "KA01AA0001,2026-11-01T12:00:00,999900\nKA01AA0001,2026-11-02T12:00:00,60\n",
    )
    return vid


def test_aw1_raising_the_capacity_releases_the_held_fill_and_logs_the_figures(client, auth):
    vid = held_car(client, auth)
    assert len(client.get(f"/vehicles/{vid}/days", headers=auth).json()["held_events"]) == 1
    response = patch(client, auth, vid, capacity_qty=60, note="tank is 60 litre, checked the manual")
    assert response.status_code == 200
    assert client.get(f"/vehicles/{vid}/days", headers=auth).json()["held_events"] == []
    raised = entries(client, "car_fact_changed")[-1]
    effect = raised.effect
    assert raised.choice == "capacity" and raised.note == "tank is 60 litre, checked the manual"
    assert effect["before"] == 40 and effect["after"] == 60 and effect["unit"] == "litre"
    assert effect["loosens"] is True and raised.leaves_evidence_out is True
    assert effect["released"]["fill_count"] == 1 and effect["released"]["fill_quantity"] == 55
    assert effect["released"]["fill_unit"] == "litre"
    assert effect["released"]["fills"][0]["quantity"] == 55
    assert effect["before_figures"]["held_fill_count"] == 1 and effect["after_figures"]["held_fill_count"] == 0
    assert effect["text"].startswith("capacity raised from 40 litre to 60 litre: releases 1 held fill, 55.00 litre")
    assert effect["released"]["flags_withdrawn"] >= 1
    assert f"{effect['released']['flags_withdrawn']} flag withdrawn" in effect["text"] or "flags withdrawn" in effect["text"]
    listed = client.get(
        "/fleet/decisions", params={"start": (now_ist().date() - timedelta(days=30)).isoformat(), "end": now_ist().date().isoformat()}, headers=auth
    ).json()
    texts = [d["text"] for car in listed["cars"] for d in car["decisions"]]
    assert any(t.startswith("capacity raised from 40 litre to 60 litre") for t in texts)
    assert listed["totals"]["leaving_evidence_out"] >= 1


@pytest.mark.parametrize("note", [None, "", "   ", "x" * 501])
def test_aw2_a_loosening_edit_needs_a_note_and_writes_nothing(client, auth, note):
    vid = held_car(client, auth)
    before = len(entries(client))
    body = {"capacity_qty": 60}
    if note is not None:
        body["note"] = note
    assert client.patch(f"/vehicles/{vid}", json=body, headers=auth).status_code == 422
    assert len(entries(client)) == before
    assert len(client.get(f"/vehicles/{vid}/days", headers=auth).json()["held_events"]) == 1
    assert client.get("/vehicles", headers=auth).json()[0]["capacity_qty"] == 40


def test_aw3_lowering_the_capacity_needs_no_note_and_says_now_holds(client, auth):
    vid = held_car(client, auth, capacity=60)
    assert client.get(f"/vehicles/{vid}/days", headers=auth).json()["held_events"] == []
    assert patch(client, auth, vid, capacity_qty=50).status_code == 200
    entry = entries(client, "car_fact_changed")[-1]
    assert entry.leaves_evidence_out is False and entry.effect["loosens"] is False
    assert "now holds 1 fill, 55.00 litre" in entry.effect["text"]
    assert entry.effect["newly_held"]["fill_count"] == 1 and entry.note is None
    assert len(client.get(f"/vehicles/{vid}/days", headers=auth).json()["held_events"]) == 1


def test_aw3_setting_a_first_capacity_and_a_note_given_anyway(client, auth):
    vid = upload_held_case(client, auth)
    assert patch(client, auth, vid, capacity_qty=40, note="read from the manual").status_code == 200
    entry = entries(client, "car_fact_changed")[-1]
    assert entry.effect["before"] is None and entry.effect["after"] == 40
    assert entry.note == "read from the manual" and entry.leaves_evidence_out is False
    assert entry.effect["text"].startswith("capacity set to 40 litre: now holds 1 fill, 55.00 litre")


def test_aw3_clearing_the_capacity_loosens_and_needs_a_note(client, auth):
    vid = held_car(client, auth)
    assert patch(client, auth, vid, capacity_qty=None).status_code == 422
    assert patch(client, auth, vid, capacity_qty=None, note="tank swapped, unknown").status_code == 200
    entry = entries(client, "car_fact_changed")[-1]
    assert entry.effect["after"] is None and entry.effect["loosens"] is True
    assert entry.effect["text"].startswith("capacity cleared (was 40 litre): releases 1 held fill, 55.00 litre")


def test_aw4_an_odometer_maximum_turns_a_backward_day_into_a_wrap(client, auth):
    vid = wrap_car(client, auth)
    assert patch(client, auth, vid, odometer_max_km=999999).status_code == 422
    assert entries(client) == [] or all(e.kind == "source_recorded" for e in entries(client))
    assert patch(client, auth, vid, odometer_max_km=999999, note="odometer rolls over at 999999").status_code == 200
    entry = entries(client, "car_fact_changed")[-1]
    assert entry.choice == "odometer_max" and entry.effect["before"] is None and entry.effect["after"] == 999999
    assert entry.effect["unit"] == "km" and entry.effect["released"]["problem_days_to_wrap"] == 1
    assert "1 odometer problem day becomes a wrap" in entry.effect["text"]
    assert entry.effect["before_figures"]["odometer_problem_days"] == 1
    assert entry.effect["after_figures"]["odometer_wrap_days"] == 1


def test_aw4_lowering_or_clearing_the_maximum_needs_no_note(client, auth):
    vid = wrap_car(client, auth)
    patch(client, auth, vid, odometer_max_km=1000000, note="rolls over")
    assert patch(client, auth, vid, odometer_max_km=999999).status_code == 200
    assert patch(client, auth, vid, odometer_max_km=None).status_code == 200
    assert patch(client, auth, vid, odometer_max_km=1000000).status_code == 422
    rows = entries(client, "car_fact_changed")
    assert [r.leaves_evidence_out for r in rows] == [True, False, False]


def test_aw5_the_same_value_is_a_no_op(client, auth):
    vid = held_car(client, auth)
    before = len(entries(client))
    assert patch(client, auth, vid, capacity_qty=40, note="same").status_code == 200
    assert patch(client, auth, vid).status_code == 200
    assert len(entries(client)) == before


def test_aw6_two_facts_in_one_request_make_two_entries_and_one_rebuild(client, auth, monkeypatch):
    vid = held_car(client, auth)
    calls = []
    from app.routers import vehicles

    original = vehicles.rebuild

    def counted(*args, **kwargs):
        calls.append(kwargs.get("commit"))
        return original(*args, **kwargs)

    monkeypatch.setattr(vehicles, "rebuild", counted)
    before = len(entries(client, "car_fact_changed"))
    response = patch(client, auth, vid, capacity_qty=60, odometer_max_km=999999, note="both read from the manual")
    assert response.status_code == 200
    rows = entries(client, "car_fact_changed")[before:]
    assert len(rows) == 2 and calls == [False]
    by_choice = {r.choice: r for r in rows}
    assert by_choice["capacity"].effect["before"] == 40 and by_choice["capacity"].effect["after"] == 60
    assert by_choice["odometer_max"].effect["before"] is None and by_choice["odometer_max"].effect["after"] == 999999
    assert by_choice["capacity"].reverses_id is None and by_choice["odometer_max"].reverses_id is None


def test_aw6_a_resolution_with_a_capacity_keeps_its_own_kind(client, auth):
    vid = held_car(client, auth)
    response = patch(client, auth, vid, capacity_qty=60, odometer_resolution_km=10, note="read from the dash")
    assert response.status_code == 200
    kinds = sorted(e.kind for e in entries(client) if e.kind != "source_recorded")
    assert kinds == ["car_fact_changed", "car_fact_changed", "resolution_recorded"]


def test_aw7_baseline_or_an_unknown_field_is_refused(client, auth):
    vid = held_car(client, auth)
    before = len(entries(client))
    for body in ({"baseline_efficiency": 30}, {"model": "X"}, {"capacity_qty": 60, "note": "x", "retired_on": "2026-01-01"}):
        assert client.patch(f"/vehicles/{vid}", json=body, headers=auth).status_code == 422
    assert len(entries(client)) == before
    car = client.get("/vehicles", headers=auth).json()[0]
    assert car["baseline_efficiency"] == 18 and car["capacity_qty"] == 40


def test_aw8_a_withdrawn_flag_carries_the_reason_and_stays_listed(client, auth):
    vid = held_car(client, auth)
    open_flags = client.get("/flags", params={"status": "open"}, headers=auth).json()
    assert any(f["kind"] == "energy_event_held" for f in open_flags)
    patch(client, auth, vid, capacity_qty=60, note="tank is 60 litre")
    withdrawn = client.get("/flags", params={"status": "withdrawn"}, headers=auth).json()
    mine = [f for f in withdrawn if f["withdrawn_reason"] == "car_facts_changed"]
    assert mine and mine[0]["withdrawn_note"].startswith("capacity raised from 40 litre to 60 litre")
    assert mine[0]["withdrawn_reason_text"] == "a fact about the car was edited"
    assert client.get(f"/flags/{mine[0]['id']}", headers=auth).status_code == 200


def test_aw9_a_failed_rebuild_stores_nothing(client, auth, monkeypatch):
    vid = held_car(client, auth)
    before = len(entries(client))
    from app.routers import vehicles

    def broken(*args, **kwargs):
        raise RuntimeError("rebuild unavailable")

    monkeypatch.setattr(vehicles, "rebuild", broken)
    response = patch(client, auth, vid, capacity_qty=60, note="tank is 60 litre")
    assert response.status_code == 500
    assert len(entries(client)) == before
    assert client.get("/vehicles", headers=auth).json()[0]["capacity_qty"] == 40


def test_aw10_recording_a_paid_only_source_needs_a_note(client, auth):
    assert client.post("/sources", json={"name": "app", "coverage": "paid_only"}, headers=auth).status_code == 422
    blank = client.post("/sources", json={"name": "app", "coverage": "paid_only", "note": " "}, headers=auth)
    assert blank.status_code == 422
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(TripSource)) == 0
    created = client.post(
        "/sources", json={"name": "app", "coverage": "paid_only", "note": "platform trips, paid only"}, headers=auth
    )
    assert created.status_code == 201
    entry = entries(client, "source_recorded")[0]
    assert entry.leaves_evidence_out is True and entry.choice == "paid_only" and entry.vehicle_id is None
    assert entry.item_kind == "source" and entry.item_id == created.json()["id"]
    assert entry.effect["text"] == (
        "source app recorded as paid_only, priority 100; no trips are read from it until a file uses it"
    )
    free = client.post("/sources", json={"name": "chip", "coverage": "all_movement", "priority": 5}, headers=auth)
    assert free.status_code == 201
    chip = entries(client, "source_recorded")[1]
    assert chip.leaves_evidence_out is False and chip.note is None and chip.effect["priority"] == 5
    again = client.post("/sources", json={"name": "chip", "coverage": "all_movement"}, headers=auth)
    assert again.status_code == 409 and len(entries(client, "source_recorded")) == 2
    listed = client.get(
        "/fleet/decisions", params={"start": (now_ist().date() - timedelta(days=30)).isoformat(), "end": now_ist().date().isoformat()}, headers=auth
    ).json()
    assert listed["totals"]["count"] == 2


def test_aw11_the_step_reset_withdraws_the_flag_with_its_reason_and_the_owners_note(client, auth):
    car_id, ids = run(client, stepped(2))
    assert record_reset(client, auth, ids[6], note="replaced the cluster in November").status_code == 200
    with client.session_factory() as s:
        flags = list(s.scalars(select(Flag).where(Flag.kind == "odometer_problem")))
    assert flags and all(f.status == "withdrawn" for f in flags)
    assert flags[0].withdrawn_reason == "odometer_step_recorded"
    assert flags[0].withdrawn_note == "replaced the cluster in November"
    shown = client.get(f"/flags/{flags[0].id}", headers=auth).json()
    assert shown["withdrawn_reason_text"] == "an odometer step was recorded as a reset"
    deleted = client.request(
        "DELETE", f"/odometer-readings/{ids[6]}/reset", json={"note": "put it back"}, headers=auth
    )
    assert deleted.status_code == 200
    today = now_ist().date()
    listed = client.get(
        "/fleet/decisions", params={"start": (today - timedelta(days=1)).isoformat(), "end": today.isoformat()}, headers=auth
    ).json()
    assert listed["totals"]["leaving_evidence_out"] == 1
    headline = report(client, auth)["headline"]["decisions"]
    assert headline["leaving_evidence_out"] == 1


def test_aw12_fact_changes_show_the_latest_change_per_fact(client, auth):
    vid = held_car(client, auth)
    first = client.get("/vehicles", headers=auth).json()[0]["fact_changes"]
    by_fact = {f["fact"]: f for f in first}
    assert by_fact["capacity"]["value"] == 40 and by_fact["capacity"]["unit"] == "litre"
    assert by_fact["capacity"]["changed_on"] == now_ist().date().isoformat()
    assert by_fact["odometer_max"]["changed_on"] is None and by_fact["odometer_max"]["note"] is None
    assert by_fact["resolution"]["changed_on"] is None
    patch(client, auth, vid, capacity_qty=60, note="second edit")
    patch(client, auth, vid, odometer_resolution_km=10, note="dash steps by 10")
    rows = {f["fact"]: f for f in client.get("/vehicles", headers=auth).json()[0]["fact_changes"]}
    assert rows["capacity"]["value"] == 60 and rows["capacity"]["note"] == "second edit"
    assert rows["resolution"]["value"] == 10 and rows["resolution"]["note"] == "dash steps by 10"
    cars = report(client, auth)["cars"]
    assert {f["fact"] for f in cars[0]["fact_changes"]} == {"capacity", "odometer_max", "resolution"}


def test_aw13_another_owners_car_is_404(client, auth):
    vid = held_car(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    assert patch(client, other, vid, capacity_qty=60, note="mine now").status_code == 404
    assert client.get("/vehicles", headers=other).json() == []
    assert client.get("/vehicles", headers=auth).json()[0]["capacity_qty"] == 40


def test_aw14_resolution_without_a_note_is_refused_and_lowering_it_is_not(client, auth):
    vid = held_car(client, auth)
    assert patch(client, auth, vid, odometer_resolution_km=10).status_code == 422
    assert patch(client, auth, vid, odometer_resolution_km=10, note="dash steps by 10").status_code == 200
    assert patch(client, auth, vid, odometer_resolution_km=5).status_code == 200
    assert patch(client, auth, vid, odometer_resolution_km=None).status_code == 200
    rows = entries(client, "resolution_recorded")
    assert [r.leaves_evidence_out for r in rows] == [True, False, False]
    assert patch(client, auth, vid, odometer_resolution_km=20).status_code == 422
