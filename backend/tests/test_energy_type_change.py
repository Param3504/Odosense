from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.config import Settings
from app.models import DailyReconciliation, EnergyEvent, Flag, VehicleEvent
from test_energy import at, car, d, ev, reading, run
from test_upload import VEHICLE_HEADER, add_source, add_vehicles, auth, make_owner, post

EVENT_HEADER = (
    "registration,kind,effective_at,note,new_energy_type,new_baseline_efficiency,new_efficiency_unit\n"
)
ENERGY_HEADER = "registration,occurred_at,event_type,energy_type,quantity,unit,is_full\n"
CHANGE = "KA01AA0001,energy_type_change,2026-11-12T12:00:00,fitted a kit,cng,14,km/kg\n"


def change(effective=at(12), baseline=14.0, unit="km/kg", etype="cng"):
    return SimpleNamespace(
        kind="energy_type_change",
        effective_at=effective,
        new_energy_type=etype,
        new_baseline_efficiency=baseline,
        new_efficiency_unit=unit,
    )


def odometer_text(last=30):
    return "registration,recorded_at,reading_km\n" + "".join(
        f"KA01AA0001,2026-11-{n:02d}T12:00:00,{1000 + 100 * (n - 1)}\n" for n in range(1, last + 1)
    )


def trips_text(short=(), last=30):
    return "registration,started_at,ended_at,distance_km,source\n" + "".join(
        f"KA01AA0001,2026-11-{n:02d}T08:00:00,2026-11-{n:02d}T09:00:00,{50 if n in short else 100},platform\n"
        for n in range(2, last + 1)
    )


def fills(rows):
    return ENERGY_HEADER + "".join(
        f"KA01AA0001,2026-11-{n:02d}T12:00:00,refuel,{kind},{qty},{unit},{full}\n"
        for n, kind, qty, unit, full in rows
    )


PETROL = [(1, "petrol", 30, "litre", "true"), (4, "petrol", 16.7, "litre", "true"), (7, "petrol", 16.7, "litre", "true"), (9, "petrol", 5, "litre", "false")]
CNG = [(13, "cng", 20, "kg", "true"), (17, "cng", 28.6, "kg", "true"), (21, "cng", 28.6, "kg", "true")]


def scene(client, auth, short=(), with_change=True):
    add_vehicles(client, auth)
    add_source(client, auth, "platform", "all_movement")
    post(client, auth, "odometer", odometer_text())
    post(client, auth, "trips", trips_text(short))
    post(client, auth, "energy", fills(PETROL))
    if with_change:
        assert post(client, auth, "vehicle_events", EVENT_HEADER + CHANGE).json()["loaded"] == 1
        assert post(client, auth, "energy", fills(CNG)).json()["loaded"] == 3
    return client.get("/vehicles", headers=auth).json()[0]["id"]


def days_and_windows(client, auth, car_id):
    body = client.get(
        f"/vehicles/{car_id}/days", params={"from": "2026-11-01", "to": "2026-11-30"}, headers=auth
    ).json()
    return {r["day"]: r for r in body["days"]}, body["energy_windows"]


def test_q1_a_change_with_a_unit_that_does_not_match_is_rejected_with_the_file_line(client, auth):
    add_vehicles(client, auth)
    text = EVENT_HEADER + (
        "KA01AA0001,energy_type_change,2026-11-12T12:00:00,,cng,14,km/l\n"
        "KA01AA0001,energy_type_change,2026-11-13T12:00:00,,cng,14,km/kg\n"
        "KA01AA0001,energy_type_change,2026-11-14T12:00:00,,steam,14,km/kg\n"
        "KA01AA0001,energy_type_change,2026-11-15T12:00:00,,cng,0,km/kg\n"
    )
    result = post(client, auth, "vehicle_events", text).json()
    assert result["loaded"] == 1 and result["rejected"] == 3
    rows = {i["row"]: i for i in result["issues"]}
    assert rows[2]["category"] == "rejected" and "does not fit energy type cng" in rows[2]["reason"]
    assert 3 not in rows and rows[4]["category"] == "rejected" and rows[5]["category"] == "rejected"
    with client.session_factory() as s:
        stored = s.scalars(select(VehicleEvent)).one()
    assert (stored.new_energy_type, stored.new_baseline_efficiency, stored.new_efficiency_unit) == ("cng", 14, "km/kg")


def test_q1_a_hybrid_cannot_have_a_change_and_a_repeat_is_a_duplicate(client, auth):
    add_vehicles(client, auth, ("KA01AA0001,Dzire,petrol,18,km/l", "KA09BB0002,Prius,hybrid,20,km/l"))
    hybrid = "KA09BB0002,energy_type_change,2026-11-12T12:00:00,,cng,14,km/kg\n"
    assert post(client, auth, "vehicle_events", EVENT_HEADER + hybrid).json()["rejected"] == 1
    assert post(client, auth, "vehicle_events", EVENT_HEADER + CHANGE).json()["loaded"] == 1
    again = post(client, auth, "vehicle_events", EVENT_HEADER + CHANGE).json()
    assert again["duplicates"] == 1 and again["loaded"] == 0
    other = EVENT_HEADER + "KA01AA0001,energy_type_change,2026-11-12T12:00:00,fitted a kit,cng,15,km/kg\n"
    assert post(client, auth, "vehicle_events", other).json()["issues"][0]["category"] == "conflict"


def test_q2_an_open_window_at_the_change_is_unverifiable_with_no_gap_and_no_flag(client, auth):
    car_id = scene(client, auth)
    days, windows = days_and_windows(client, auth, car_id)
    petrol = [w for w in windows if w["energy_type"] == "petrol"]
    open_window = next(w for w in petrol if w["closed_at"] is None)
    assert open_window["state"] == "unverifiable" and open_window["reason"] == "type_changed"
    assert open_window["gap_qty"] is None and open_window["unit"] == "litre"
    with client.session_factory() as s:
        flags = list(s.scalars(select(Flag).where(Flag.kind == "energy_unverifiable", Flag.status != "withdrawn")))
    assert [f for f in flags if str(f.facts.get("subject", "")).startswith("petrol")] == []
    assert days["2026-11-10"]["state"] != "problem"


def test_q2_pure_engine_closes_the_open_window_as_type_changed():
    events = [ev(1, at(1), 30, odo=1000), ev(2, at(4), 16.7, odo=1300), ev(3, at(6), 5, full=False)]
    readings = [reading(at(n), 1000 + 100 * (n - 1)) for n in range(1, 9)]
    windows, _, _ = run(events, readings, resets=[change(at(8))], latest=d(8))
    states = [(w["state"], w["reason"]) for w in windows]
    assert states[0] == ("ok", None) and states[-1] == ("unverifiable", "type_changed")
    assert windows[-1]["gap_qty"] is None and windows[-1]["is_estimate"] is False


def test_q3_a_refuel_of_the_old_type_after_the_date_is_rejected_naming_the_event_kind(client, auth):
    scene(client, auth)
    late = fills([(15, "petrol", 20, "litre", "true"), (10, "petrol", 20, "litre", "true")])
    result = post(client, auth, "energy", late).json()
    assert result["loaded"] == 1 and result["rejected"] == 1
    issue = result["issues"][0]
    assert issue["row"] == 2
    assert issue["reason"] == (
        "energy type petrol does not fit vehicle energy type cng after the energy_type_change event"
    )
    with client.session_factory() as s:
        assert s.scalar(select(EnergyEvent).where(EnergyEvent.quantity == 20, EnergyEvent.occurred_at == datetime(2026, 11, 15, 12))) is None


def test_q4_days_after_the_change_carry_baseline_changed_and_start_no_episode(client, auth):
    car_id = scene(client, auth, short=(13, 14, 15), with_change=False)
    kinds = {f["kind"] for f in client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json() if f["status"] != "withdrawn"}
    assert "distance_persistent" in kinds
    assert post(client, auth, "vehicle_events", EVENT_HEADER + CHANGE).json()["loaded"] == 1
    live = [f for f in client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json() if f["status"] != "withdrawn" and f["kind"] == "distance_persistent"]
    assert live == []
    days, _ = days_and_windows(client, auth, car_id)
    settings = Settings()
    span = int(settings.settling_days + settings.window_days)
    for n in range(12, 12 + span + 1):
        assert days[f"2026-11-{n:02d}"]["reason"] == "baseline_changed", n
    assert days["2026-11-11"]["reason"] != "baseline_changed"
    assert days[f"2026-11-{12 + span + 1:02d}"]["reason"] != "baseline_changed"
    assert days["2026-11-13"]["problem"] != "none"


def test_q5_the_new_era_uses_the_events_baseline_and_its_own_history_restarts():
    events = [
        ev(1, at(1), 30, odo=1000),
        ev(2, at(3), 10, odo=1200),
        ev(3, at(5), 10, odo=1400),
        ev(4, at(7), 10, odo=1600),
        ev(5, at(9), 10, odo=1800),
        ev(6, at(11), 30, etype="cng", unit="kg", odo=2000),
        ev(7, at(13), 14.3, etype="cng", unit="kg", odo=2200),
    ]
    readings = [reading(at(n), 1000 + 100 * (n - 1)) for n in range(1, 15)]
    windows, _, _ = run(events, readings, resets=[change(at(10), 14.0, "km/kg")], latest=d(14))
    petrol = [w for w in windows if w["energy_type"] == "petrol"]
    new = [w for w in windows if w["energy_type"] == "cng"]
    assert [w["efficiency_source"] for w in petrol if w["closed_at"]][-1] == "own"
    assert new[0]["efficiency_source"] == "model_baseline" and new[0]["efficiency"] == 14.0
    assert new[0]["efficiency_unit"] == "km/kg" and petrol[0]["efficiency_unit"] == "km/l"
    assert new[0]["state"] == "ok"


def test_q6_an_old_petrol_window_keeps_litre_and_a_cng_window_kg(client, auth):
    car_id = scene(client, auth)
    _, windows = days_and_windows(client, auth, car_id)
    assert {w["unit"] for w in windows if w["energy_type"] == "petrol"} == {"litre"}
    assert {w["unit"] for w in windows if w["energy_type"] == "cng"} == {"kg"}
    assert {w["efficiency_unit"] for w in windows if w["energy_type"] == "cng"} == {"km/kg"}
    assert all(w["used_qty"] < 30 for w in windows if w["energy_type"] == "cng" and w["closed_at"])
    cng = [w for w in windows if w["energy_type"] == "cng" and w["closed_at"]]
    assert len(cng) == 2 and all(w["state"] == "ok" for w in cng)
    assert all(w["efficiency"] == 14.0 for w in cng)


def test_q7_without_the_event_a_cng_quantity_on_a_petrol_car_is_rejected_with_the_extra_sentence(client, auth):
    add_vehicles(client, auth)
    result = post(client, auth, "energy", fills([(13, "cng", 20, "kg", "true")])).json()
    assert result["rejected"] == 1
    assert result["issues"][0]["reason"] == (
        "energy type cng does not fit vehicle energy type petrol; "
        "if the car was converted, record an energy type change"
    )
    quiet = post(client, auth, "energy", ENERGY_HEADER.replace(",energy_type", "") + "KA01AA0001,2026-11-13T12:00:00,refuel,20,kg,true\n").json()
    assert quiet["rejected"] == 1


def test_q_the_baseline_view_uses_the_current_era(client, auth):
    car_id = scene(client, auth)
    assert client.get("/vehicles/%d/baseline" % car_id, headers=auth).json()["efficiency_unit"] == "km/kg"


def test_q_a_car_with_no_change_event_is_unchanged(client, auth):
    car_id = scene(client, auth, with_change=False)
    days, windows = days_and_windows(client, auth, car_id)
    assert {w["energy_type"] for w in windows} == {"petrol"}
    assert all(r["reason"] != "baseline_changed" for r in days.values())
    assert client.get(f"/vehicles/{car_id}/baseline", headers=auth).json()["efficiency_unit"] == "km/l"
