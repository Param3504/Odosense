import json
from shownless import no_period
from datetime import datetime

from test_energy import add_event
from test_flagging import numbers
from test_report import build, report
from test_upload import auth


def typed(kind, unit, efficiency, efficiency_unit, fills):
    def extra(session, owner, car):
        car.energy_type = kind
        car.baseline_efficiency = efficiency
        car.efficiency_unit = efficiency_unit
        for hour, quantity in fills:
            add_event(
                session, owner, car, datetime(2026, 11, 2, hour), quantity, odo=1200, etype=kind, unit=unit
            )

    return extra


def ev(*quantities):
    return typed("ev", "kWh", 6, "km/kWh", [(13, 50)] + [(14 + i, q) for i, q in enumerate(quantities)])


def petrol(*quantities):
    return typed("petrol", "litre", 18, "km/l", [(13, 30)] + [(14 + i, q) for i, q in enumerate(quantities)])


def cng(*quantities):
    return typed("cng", "kg", 20, "km/kg", [(13, 12)] + [(14 + i, q) for i, q in enumerate(quantities)])


def energy_flags(body):
    return [
        f
        for c in body["cars"]
        for f in c["flags"] + c["held"] + c["watch"]
        if f["kind"] == "energy_without_distance"
    ]


def test_ab1_one_small_charge_is_a_note_and_not_a_flag(client, auth):
    ids = build(client, [("OOO", ev(6))])
    body = report(client, auth)
    assert energy_flags(body) == []
    notes = body["checks"]["standby_notes"]
    assert len(notes) == 1
    assert notes[0]["event_count"] == 1 and notes[0]["quantity"] == 6.0 and notes[0]["unit"] == "kWh"
    assert notes[0]["vehicle_id"] == ids[0] and notes[0]["minimum"] == 15
    assert body["cars"][0]["standby_notes"] == 1


def test_ab2_a_large_charge_is_a_flag_as_before_and_has_no_note(client, auth):
    build(client, [("OOO", ev(20))])
    body = report(client, auth)
    assert len(energy_flags(body)) == 1
    assert body["checks"]["standby_notes"] == []


def test_ab3_three_small_charges_add_up_to_one_flag(client, auth):
    build(client, [("OOO", ev(6, 6, 6))])
    body = report(client, auth)
    flags = energy_flags(body)
    assert len(flags) == 1
    assert flags[0]["unexplained_energy"] == 18.0
    assert body["checks"]["standby_notes"] == []


def test_ab4_petrol_chain_total_and_a_lone_small_fill(client, auth):
    build(client, [("OOO", petrol(3, 6)), ("OOO", petrol(3))])
    body = report(client, auth)
    assert len(energy_flags(body)) == 1
    notes = body["checks"]["standby_notes"]
    assert len(notes) == 1 and notes[0]["quantity"] == 3.0 and notes[0]["unit"] == "litre"
    assert notes[0]["minimum"] == 5


def test_ab5_cng_has_its_own_minimum_and_units_are_never_added(client, auth):
    build(client, [("OOO", cng(3)), ("OOO", cng(5)), ("OOO", ev(6)), ("OOO", petrol(3))])
    body = report(client, auth)
    assert len(energy_flags(body)) == 1
    notes = {n["unit"]: n for n in body["checks"]["standby_notes"]}
    assert set(notes) == {"kg", "kWh", "litre"}
    assert notes["kg"]["minimum"] == 4 and notes["kg"]["quantity"] == 3.0
    assert notes["kWh"]["minimum"] == 15 and notes["litre"]["minimum"] == 5


def test_ab6_note_text_comes_from_its_row_and_is_not_a_flag(client, auth):
    build(client, [("OOO", ev(6, 6))])
    body = report(client, auth)
    note = body["checks"]["standby_notes"][0]
    assert numbers(note["text"]) == {
        float(note["event_count"]),
        note["quantity"],
        float(note["minimum"]),
        2026.0,
        11.0,
        2.0,
    }
    assert note["first_day"] == "2026-11-02" and note["last_day"] == "2026-11-02"
    assert "a note, not a flag" in note["text"]
    assert body["cars_flagged"] == 0 and body["headline"]["cars_flagged"]["count"] == 0
    assert body["cars"][0]["flagged"] is False
    assert "driver" not in json.dumps(body).lower()
    assert all(c["state_counts"]["problem"] == 0 for c in body["cars"])


def test_ab7_settings_ranges_and_lowering_turns_a_note_into_a_flag(client, auth):
    build(client, [("OOO", ev(6))])
    for bad in (0.9, 151):
        refused = client.put("/settings", json={"standby_min_kwh": bad}, headers=auth)
        assert refused.status_code == 422
        assert "from 1 to 150" in refused.json()["errors"][0]["message"]
    for low, high in (("standby_min_litre", 0.4), ("standby_min_kg", 0.2)):
        assert client.put("/settings", json={low: high}, headers=auth).status_code == 422
    assert client.put("/settings", json={"standby_min_kwh": 150, "note": "checked"}, headers=auth).status_code == 200
    assert client.put("/settings", json={"standby_min_kwh": 1}, headers=auth).status_code == 200
    body = report(client, auth)
    assert len(energy_flags(body)) == 1
    assert body["checks"]["standby_notes"] == []
    assert client.put("/settings", json={"standby_min_kwh": 15, "note": "checked"}, headers=auth).status_code == 200
    body = report(client, auth)
    assert energy_flags(body) == []
    assert len(body["checks"]["standby_notes"]) == 1


def test_ab9_the_headline_counts_notes_in_the_report_week(client, auth):
    ids = build(client, [("OOO", ev(6)), ("OOO", ev(6, 6)), "OOO"])
    body = report(client, auth)
    headline = body["headline"]["standby_notes"]
    assert headline["count"] == len(body["checks"]["standby_notes"]) == 2
    assert {c["vehicle_id"] for c in headline["cars"]} == {ids[0], ids[1]}
    early = report(client, auth, end="2026-10-20")
    assert no_period(early["headline"]["standby_notes"]) == {"count": 0, "cars": []}
    assert early["checks"]["standby_notes"] == []


def test_ab_a_report_read_writes_nothing_and_owners_are_separate(client, auth):
    from sqlalchemy import func, select

    from app.models import StandbyNote
    from test_upload import make_owner

    build(client, [("OOO", ev(6))])
    other = make_owner(client, "B Cabs", "token-b")
    assert report(client, other)["checks"]["standby_notes"] == []
    with client.session_factory() as s:
        before = s.scalar(select(func.count()).select_from(StandbyNote))
    report(client, auth)
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(StandbyNote)) == before == 1
