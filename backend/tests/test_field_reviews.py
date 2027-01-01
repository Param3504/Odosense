from datetime import datetime

from sqlalchemy import select

from app.models import DecisionLog, EnergyEvent, EnergyEventFieldReview, EnergyEventReview, EnergyWindow
from app.notes import NOTE_REGISTER
from test_conflicts import ENERGY, ODO, PLATE, car_with_readings, conflicts_of, fill_scene, listed, log
from test_upload import add_vehicles, auth, make_owner, post

EV = "TN09CC0909"
HEADER = "registration,occurred_at,event_type,quantity,unit,is_full,odometer_km,measure_point\n"


def set_unit(client, event_id, unit):
    with client.session_factory() as s:
        s.get(EnergyEvent, event_id).unit = unit
        s.commit()


def reviews(client):
    with client.session_factory() as s:
        return list(s.scalars(select(EnergyEventFieldReview)))


def windows(client):
    with client.session_factory() as s:
        return list(s.scalars(select(EnergyWindow).order_by(EnergyWindow.id)))


def ev_scene(client, auth):
    add_vehicles(client, auth, rows=(f"{EV},Nexon,ev,6,km/kWh",))
    post(client, auth, "odometer", ODO + "".join(f"{EV},2026-11-{d:02d}T20:00:00,{1000 + 100 * d}\n" for d in range(1, 21)))
    text = HEADER + "".join(
        f"{EV},2026-11-{d:02d}T13:00:00,charge,{q},kWh,true,{odo},wall\n"
        for d, q, odo in ((5, 30, 1500), (9, 40, 1900), (13, 30, 2300))
    )
    assert post(client, auth, "energy", text).status_code == 200
    with client.session_factory() as s:
        return s.scalars(select(EnergyEvent).where(EnergyEvent.quantity == 40)).one().id


def test_bo1_a_unit_conflict_can_be_used_and_the_stored_row_keeps_its_unit(client, auth):
    event = fill_scene(client, auth, quantity=40, odometer=1900)
    set_unit(client, event, "kg")
    body = post(client, auth, "energy", ENERGY + f"{PLATE},2026-11-09T13:00:00,refuel,40,litre,true,1900\n").json()
    assert body["conflicts"] == 1
    row = conflicts_of(client)[0]
    assert row.actionable is True and row.stored == {"unit": "kg"} and row.uploaded == {"unit": "litre"}
    item = listed(client, auth)["items"][0]
    assert "has 40 litre for 2026-11-09T13:00:00; the stored figure is 40 kg." in item["text"]
    assert "cannot be changed" not in item["text"]
    assert item["text"].endswith("Use the uploaded figure to correct the stored fill, or Keep the stored figure.")
    assert client.post(f"/row-conflicts/{row.id}/use", json={"note": " "}, headers=auth).status_code == 422
    done = client.post(f"/row-conflicts/{row.id}/use", json={"note": "slip says litre"}, headers=auth)
    assert done.status_code == 200 and done.json()["state"] == "used"
    stored = reviews(client)
    assert len(stored) == 1 and stored[0].fields == ["unit"] and stored[0].unit == "litre"
    with client.session_factory() as s:
        assert s.get(EnergyEvent, event).unit == "kg"
    assert {w.unit for w in windows(client) if w.state != "pending"} <= {"litre"}
    entry = log(client)[0]
    assert "kg" in entry.effect["text"] and "litre" in entry.effect["text"]
    assert entry.effect["stored"] == {"unit": "kg"} and entry.effect["uploaded_figure"] == {"unit": "litre"}


def test_bo2_a_measure_point_conflict_changes_the_window_and_reverse_restores_it(client, auth):
    event = ev_scene(client, auth)
    before = [w.measure_point for w in windows(client)]
    assert "wall" in before and "battery" not in before
    changed = HEADER + f"{EV},2026-11-09T13:00:00,charge,40,kWh,true,1900,battery\n"
    assert post(client, auth, "energy", changed).json()["conflicts"] == 1
    row = conflicts_of(client)[0]
    assert row.actionable is True and row.stored == {"measure_point": "wall"}
    assert client.post(f"/row-conflicts/{row.id}/use", json={"note": "charged at the battery"}, headers=auth).status_code == 200
    assert "battery" in [w.measure_point for w in windows(client)]
    assert reviews(client)[0].fields == ["measure_point"] and reviews(client)[0].measure_point == "battery"
    with client.session_factory() as s:
        assert s.get(EnergyEvent, event).measure_point == "wall"
    assert client.post(f"/row-conflicts/{row.id}/reverse", json={"note": "was wall"}, headers=auth).status_code == 200
    assert "battery" not in [w.measure_point for w in windows(client)]
    first, second = log(client)
    assert second.choice == "reversed" and second.reverses_id == first.id
    assert reviews(client)[0].measure_point == "wall"


def test_bo3_an_amount_conflict_writes_the_review_and_changes_no_window(client, auth):
    fill_scene(client, auth, quantity=40, odometer=1900)
    before = [(w.state, w.gap_qty, w.unit) for w in windows(client)]
    changed = ENERGY.replace("odometer_km", "odometer_km,amount") + f"{PLATE},2026-11-09T13:00:00,refuel,40,litre,true,1900,100\n"
    assert post(client, auth, "energy", changed).json()["conflicts"] == 1
    row = conflicts_of(client)[0]
    assert client.post(f"/row-conflicts/{row.id}/use", json={"note": "bill says 100"}, headers=auth).status_code == 200
    assert reviews(client)[0].fields == ["amount"] and reviews(client)[0].amount == 100
    assert [(w.state, w.gap_qty, w.unit) for w in windows(client)] == before
    assert "amount is not read by any rule" in log(client)[0].effect["text"]


def test_bo4_quantity_and_unit_are_applied_together_and_never_summed(client, auth):
    event = fill_scene(client, auth, quantity=40, odometer=1900)
    set_unit(client, event, "kg")
    body = post(client, auth, "energy", ENERGY + f"{PLATE},2026-11-09T13:00:00,refuel,45,litre,true,1900\n").json()
    assert body["conflicts"] == 1
    row = conflicts_of(client)[0]
    assert set(row.uploaded) == {"quantity", "unit"} and row.actionable is True
    assert client.post(f"/row-conflicts/{row.id}/use", json={"note": "both wrong"}, headers=auth).status_code == 200
    with client.session_factory() as s:
        quantity = s.scalars(select(EnergyEventReview)).one()
        assert quantity.corrected_quantity == 45 and quantity.status == "corrected"
    assert reviews(client)[0].fields == ["unit"] and reviews(client)[0].unit == "litre"
    text = log(client)[0].effect["text"]
    assert "85" not in text and "kg" in text and "litre" in text


def test_bo5_a_fill_left_out_with_a_conflict_must_be_reversed_first(client, auth):
    event = fill_scene(client, auth, quantity=40, odometer=1900)
    changed = ENERGY.replace("odometer_km", "odometer_km,amount") + f"{PLATE},2026-11-09T13:00:00,refuel,40,litre,true,1900,100\n"
    post(client, auth, "energy", changed)
    row = conflicts_of(client)[0]
    with client.session_factory() as s:
        stored = s.get(EnergyEvent, event)
        s.add(
            EnergyEventReview(
                owner_id=stored.owner_id,
                vehicle_id=stored.vehicle_id,
                energy_event_id=event,
                status="excluded",
                note="duplicate",
                decided_at=datetime(2026, 11, 20),
            )
        )
        s.commit()
    refused = client.post(f"/row-conflicts/{row.id}/use", json={"note": "slip"}, headers=auth)
    assert refused.status_code == 409 and "reverse that decision first" in refused.json()["detail"]["sentence"]
    assert reviews(client) == []


def test_bo6_only_an_odometer_figure_with_a_null_side_is_still_not_actionable(client, auth):
    car_with_readings(client, auth)
    post(client, auth, "energy", "registration,occurred_at,event_type,quantity,unit\n" + f"{PLATE},2026-11-09T13:00:00,refuel,40,litre\n")
    post(client, auth, "energy", ENERGY + f"{PLATE},2026-11-09T13:00:00,refuel,40,litre,true,1900\n")
    row = conflicts_of(client)[0]
    assert row.actionable is False
    assert "cannot be changed from the page" in listed(client, auth)["items"][0]["text"]
    assert client.post(f"/row-conflicts/{row.id}/use", json={"note": "x"}, headers=auth).status_code == 409


def test_bo7_a_reviewed_field_is_listed_beside_the_fill_and_owners_are_separate(client, auth):
    fill_scene(client, auth, quantity=40, odometer=1900)
    changed = ENERGY.replace("odometer_km", "odometer_km,amount") + f"{PLATE},2026-11-09T13:00:00,refuel,40,litre,true,1900,100\n"
    post(client, auth, "energy", changed)
    row = conflicts_of(client)[0]
    client.post(f"/row-conflicts/{row.id}/use", json={"note": "bill says 100"}, headers=auth)
    car = next(c for c in client.get("/fleet/report", headers=auth).json()["cars"] if c["registration"] == PLATE)
    shown = [c for c in car["corrections"] if c["kind"] == "fill_fields"]
    assert len(shown) == 1 and shown[0]["corrected"] == "amount 100.0" and shown[0]["uploaded"] == "amount not given"
    other = make_owner(client, "B Cabs", "token-b")
    assert client.post(f"/row-conflicts/{row.id}/use", json={"note": "x"}, headers=other).status_code == 404
    assert any(e["kind"] == "row_conflict" for e in NOTE_REGISTER)
    with client.session_factory() as s:
        assert s.scalars(select(DecisionLog).where(DecisionLog.kind == "row_conflict_decided")).first() is not None
