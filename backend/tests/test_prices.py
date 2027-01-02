from datetime import date, datetime

from sqlalchemy import func, select

from app.config import Settings
from app.engine.money import efficiency_for, estimate, price_in_force
from app.models import BaselineCheck, EnergyPrice, EnergyWindow, Flag, Owner, TripSource, Vehicle
from app.services.flags import run_flag_pass
from app.services.rebuild import rebuild
from test_flagging import START, add_pattern, fact_numbers, numbers
from test_report import build, held_high_fleet, mixed_fleet, report
from test_ratio import api_car
from test_upload import auth, make_owner

NOW = datetime(2026, 12, 1, 9)
LATEST = date(2026, 11, 4)


def add_car(session, owner, registration, energy_type="petrol", efficiency=18.0, unit=None):
    unit = unit or {"petrol": "km/l", "diesel": "km/l", "cng": "km/kg", "ev": "km/kWh", "hybrid": "km/l"}[energy_type]
    car = Vehicle(
        owner_id=owner.id,
        registration=registration,
        model="Dzire",
        energy_type=energy_type,
        baseline_efficiency=efficiency,
        efficiency_unit=unit,
    )
    session.add(car)
    session.flush()
    return car


def owner_of(session, name="A Cabs"):
    return session.scalars(select(Owner).where(Owner.name == name)).one()


def put_price(session, owner, energy_type="petrol", price=100.0, effective_from=date(2026, 10, 1), currency="INR"):
    unit = {"petrol": "litre", "diesel": "litre", "cng": "kg", "ev": "kWh"}[energy_type]
    session.add(
        EnergyPrice(
            owner_id=owner.id,
            energy_type=energy_type,
            unit=unit,
            price_per_unit=price,
            currency=currency,
            effective_from=effective_from,
            created_at=datetime(2026, 12, 1),
        )
    )
    session.flush()


def gap_windows(session, owner, car, gaps=(3.0, 3.0), energy_type="diesel", unit="litre", closes=(2, 4)):
    for close, gap in zip(closes, gaps):
        session.add(
            EnergyWindow(
                owner_id=owner.id,
                vehicle_id=car.id,
                energy_type=energy_type,
                unit=unit,
                opened_at=datetime(2026, 11, close - 1, 12),
                closed_at=datetime(2026, 11, close, 12),
                open_basis="full_fill",
                open_day=date(2026, 11, close - 1),
                close_day=date(2026, 11, close),
                used_qty=20.0 + gap,
                expected_qty=20.0,
                efficiency_unit="km/l",
                state="gap",
                gap_qty=gap,
            )
        )
    session.flush()


def flag_pass(session, owner, now=NOW):
    run_flag_pass(session, owner.id, Settings(), LATEST, now, "data_changed", None, False)
    session.flush()


def distance_car(session, owner, registration, energy_type="petrol", efficiency=18.0, letters="GGGG", gap_gps=86.0):
    car = add_car(session, owner, registration, energy_type, efficiency)
    if session.scalars(select(TripSource).where(TripSource.owner_id == owner.id)).first() is None:
        session.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
    add_pattern(session, owner, car, letters, start=START, gap_gps=gap_gps)
    session.flush()
    return car


def keys_of(value, found=None):
    found = set() if found is None else found
    if isinstance(value, dict):
        for key, item in value.items():
            found.add(key)
            keys_of(item, found)
    elif isinstance(value, list):
        for item in value:
            keys_of(item, found)
    return found


def stored(client, vehicle_id, kind=None):
    with client.session_factory() as s:
        query = select(Flag).where(Flag.vehicle_id == vehicle_id).order_by(Flag.id)
        return [f for f in s.scalars(query) if kind is None or f.kind == kind]


def test_m1_without_a_price_nothing_shows_money_and_the_order_is_unchanged(client, auth):
    ids = build(client, ["GGGG", "OOOO", "GGGGG"])
    body = report(client, auth)
    assert "estimated_value" not in keys_of(body) and "value_currency" not in keys_of(body)
    assert body["headline"]["estimated_value_total"] is None
    flags = client.get("/flags", headers=auth).json()
    assert flags and "estimated_value" not in keys_of(flags)
    for row in flags:
        assert "stimate at your recorded price" not in row["explanation"]
    assert [c["vehicle_id"] for c in body["cars"]] == [ids[0], ids[2], ids[1]]
    assert all(f.estimated_value is None for vid in ids for f in stored(client, vid))


def test_m2_a_measured_energy_flag_is_valued_from_the_unexplained_litres(client, auth):
    with client.session_factory() as s:
        owner = owner_of(s)
        car = add_car(s, owner, "KA01DD0001", "diesel", 16.0)
        gap_windows(s, owner, car)
        put_price(s, owner, "diesel", 90.0)
        flag_pass(s, owner)
        s.commit()
        flag = s.scalars(select(Flag).where(Flag.kind == "energy_gap")).one()
        assert flag.unexplained_energy == 6.0
        assert flag.estimated_value == 540.0 and flag.value_basis == "measured_energy" and flag.value_currency == "INR"
        assert (
            "Estimate at your recorded price: 540.00 INR (6.00 litre at 90.00 INR per litre, price from 2026-10-01)."
            in flag.explanation
        )
        assert numbers(flag.explanation) <= fact_numbers(flag.facts)
        assert "Estimated from the car's efficiency" not in flag.explanation and "wall price" not in flag.explanation
        assert flag.facts["estimated_value"] == 540.0 and flag.facts["currency"] == "INR"


def test_m3_a_distance_flag_is_valued_from_km_at_the_models_figure(client, auth):
    with client.session_factory() as s:
        owner = owner_of(s)
        car = distance_car(s, owner, "KA01AA0001", efficiency=14.0)
        put_price(s, owner, "petrol", 100.0)
        rebuild(s, owner.id, {car.id}, None, NOW, "data_changed")
        s.commit()
        flag = s.scalars(select(Flag).where(Flag.kind == "distance_persistent")).one()
        assert flag.unexplained_km == 56.0
        assert flag.estimated_value == 400.0 and flag.value_basis == "km_at_car_figure"
        assert flag.facts["value_efficiency"] == 14.0 and flag.facts["value_km"] == 56.0
        assert flag.facts["value_efficiency_source"] == "model" and flag.facts["efficiency_unit"] == "km/l"
        assert "Estimated from the car's efficiency: 56.0 km at 14.0 km/l (model figure)." in flag.explanation
        assert numbers(flag.explanation) <= fact_numbers(flag.facts)
        check = s.scalars(select(BaselineCheck).where(BaselineCheck.vehicle_id == car.id)).first()
        if check is None:
            check = BaselineCheck(owner_id=owner.id, vehicle_id=car.id, state="ok", efficiency_unit="km/l")
            s.add(check)
        check.own_efficiency = 16.0
        check.model_efficiency = 14.0
        check.windows_used = 3
        s.flush()
        flag_pass(s, owner)
        s.commit()
        again = s.scalars(select(Flag).where(Flag.kind == "distance_persistent")).one()
        assert again.estimated_value == 350.0 and again.facts["value_efficiency"] == 16.0
        assert again.facts["value_efficiency_source"] == "own"
        assert "(own history)" in again.explanation and "model figure" not in again.explanation
        assert numbers(again.explanation) <= fact_numbers(again.facts)


def test_m3_own_history_needs_enough_windows_and_an_ev_adds_the_wall_loss():
    settings = Settings()
    car = Vehicle(energy_type="ev", baseline_efficiency=6.0, efficiency_unit="km/kWh")
    few = BaselineCheck(own_efficiency=7.0, windows_used=2)
    enough = BaselineCheck(own_efficiency=7.0, windows_used=3)
    assert efficiency_for(car, few, settings)["source"] == "model"
    assert efficiency_for(car, None, settings)["value"] == 6.0
    assert efficiency_for(car, enough, settings) == {"value": 7.0, "unit": "km/kWh", "source": "own"}
    episode = {"kind": "distance_persistent", "unexplained_km": 56.0, "facts": {}, "last_as_of": LATEST}
    price = {"energy_type": "ev", "unit": "kWh", "price_per_unit": 10.0, "currency": "INR", "effective_from": date(2026, 10, 1)}
    shown = estimate(episode, "ev", price, {"value": 6.0, "unit": "km/kWh", "source": "model"}, settings)
    assert shown["estimated_value"] == round(56.0 / 6.0 * 1.12 * 10.0, 2)
    assert shown["price_basis"] == "wall" and shown["value_qty"] == round(56.0 / 6.0 * 1.12, 2)


def test_m3_kinds_without_a_figure_have_no_value():
    price = {"energy_type": "petrol", "unit": "litre", "price_per_unit": 100.0, "currency": "INR", "effective_from": date(2026, 10, 1)}
    eff = {"value": 18.0, "unit": "km/l", "source": "model"}
    for kind in ("odometer_problem", "gps_exceeds_odometer", "energy_event_held"):
        episode = {"kind": kind, "unexplained_km": 50.0, "unexplained_energy": 5.0, "energy_unit": "litre", "facts": {}}
        assert estimate(episode, "petrol", price, eff, Settings()) is None
    suspect = {"kind": "energy_unverifiable", "unexplained_energy": 4.0, "energy_unit": "litre", "facts": {"estimate_suspect": False}}
    assert estimate(suspect, "petrol", price, eff, Settings()) is None
    suspect["facts"]["estimate_suspect"] = True
    assert estimate(suspect, "petrol", price, eff, Settings())["estimated_value"] == 400.0
    wrong_unit = {"kind": "energy_gap", "unexplained_energy": 4.0, "energy_unit": "kg", "facts": {}}
    assert estimate(wrong_unit, "petrol", price, eff, Settings()) is None
    assert estimate({"kind": "distance_persistent", "unexplained_km": 5.0, "facts": {}}, "hybrid", price, eff, Settings()) is None
    assert estimate({"kind": "distance_persistent", "unexplained_km": 5.0, "facts": {}}, "petrol", None, eff, Settings()) is None


def test_m4_cars_are_ordered_by_value_and_the_total_needs_every_flagged_car_valued(client, auth):
    with client.session_factory() as s:
        owner = owner_of(s)
        quiet = distance_car(s, owner, "KA01AA0001", letters="OOOO")
        c = distance_car(s, owner, "KA03CC0003", "cng", 14.0)
        b = distance_car(s, owner, "KA05BB0005", "petrol", 14.0)
        rebuild(s, owner.id, {quiet.id, b.id, c.id}, None, NOW, "data_changed")
        a = add_car(s, owner, "KA09AA0009", "diesel", 16.0)
        gap_windows(s, owner, a)
        put_price(s, owner, "diesel", 90.0)
        put_price(s, owner, "petrol", 100.0)
        flag_pass(s, owner)
        s.commit()
        ids = {"a": a.id, "b": b.id, "c": c.id, "quiet": quiet.id}
    body = report(client, auth)
    order = [car["vehicle_id"] for car in body["cars"]]
    assert order[:3] == [ids["a"], ids["b"], ids["c"]] and order[3] == ids["quiet"]
    assert [c["vehicle_id"] for c in body["headline"]["cars_flagged"]["cars"]] == order[:3]
    values = {c["vehicle_id"]: c["estimated_value"] for c in body["cars"]}
    assert values[ids["a"]] == 540.0 and values[ids["b"]] == 400.0 and values[ids["c"]] is None
    assert body["cars"][2]["value_partial"] is True and body["cars"][0]["value_partial"] is False
    assert body["headline"]["estimated_value_total"] is None
    with client.session_factory() as s:
        put_price(s, owner_of(s), "cng", 50.0)
        flag_pass(s, owner_of(s))
        s.commit()
    full = report(client, auth)
    assert full["headline"]["estimated_value_total"] == 540.0 + 400.0 + 200.0
    assert full["headline"]["value_currency"] == "INR"
    assert [c["vehicle_id"] for c in full["cars"]][:3] == [ids["a"], ids["b"], ids["c"]]


def test_m5_a_price_after_the_flag_is_not_used_and_the_latest_earlier_one_is(client, auth):
    with client.session_factory() as s:
        owner = owner_of(s)
        car = add_car(s, owner, "KA01DD0001", "diesel", 16.0)
        gap_windows(s, owner, car)
        put_price(s, owner, "diesel", 80.0, date(2026, 9, 1))
        put_price(s, owner, "diesel", 90.0, date(2026, 10, 1))
        put_price(s, owner, "diesel", 200.0, date(2026, 12, 1))
        flag_pass(s, owner)
        s.commit()
        flag = s.scalars(select(Flag)).one()
        assert flag.estimated_value == 540.0 and flag.facts["price_from"] == "2026-10-01"
    with client.session_factory() as s:
        for row in s.scalars(select(EnergyPrice).where(EnergyPrice.effective_from < date(2026, 12, 1))):
            s.delete(row)
        s.flush()
        flag_pass(s, owner_of(s))
        s.commit()
        flag = s.scalars(select(Flag)).one()
        assert flag.estimated_value is None and "Estimate at your recorded price" not in flag.explanation


def test_m5_price_in_force_picks_the_latest_date_not_after_the_day():
    rows = [
        {"energy_type": "petrol", "effective_from": date(2026, 1, 1), "n": 1},
        {"energy_type": "petrol", "effective_from": date(2026, 6, 1), "n": 2},
        {"energy_type": "diesel", "effective_from": date(2026, 7, 1), "n": 3},
    ]
    assert price_in_force(rows, "petrol", date(2026, 6, 1))["n"] == 2
    assert price_in_force(rows, "petrol", date(2026, 5, 31))["n"] == 1
    assert price_in_force(rows, "petrol", date(2025, 12, 31)) is None
    assert price_in_force(rows, "cng", date(2026, 12, 1)) is None


def body_of(**changes):
    body = {"energy_type": "petrol", "price_per_unit": 100.0, "currency": "INR", "effective_from": "2026-10-01"}
    body.update(changes)
    return body


def test_m6_one_currency_one_price_per_type_and_date_and_positive_prices(client, auth):
    assert client.post("/prices", json=body_of(), headers=auth).status_code == 201
    other = client.post("/prices", json=body_of(energy_type="diesel", currency="USD"), headers=auth)
    assert other.status_code == 422 and "INR" in other.json()["detail"]["sentence"]
    assert client.post("/prices", json=body_of(), headers=auth).status_code == 409
    assert client.post("/prices", json=body_of(price_per_unit=0), headers=auth).status_code == 422
    assert client.post("/prices", json=body_of(price_per_unit=-3), headers=auth).status_code == 422
    assert client.post("/prices", json=body_of(currency=""), headers=auth).status_code == 422
    assert client.post("/prices", json=body_of(currency="ABCDEFGHI"), headers=auth).status_code == 422
    assert client.post("/prices", json=body_of(note="x" * 201), headers=auth).status_code == 422
    foreign = make_owner(client, "B Cabs", "token-b")
    row = client.get("/prices", headers=auth).json()[0]
    assert client.delete(f"/prices/{row['id']}", headers=foreign).status_code == 404
    assert client.delete("/prices/999", headers=auth).status_code == 404
    assert len(client.get("/prices", headers=auth).json()) == 1
    assert client.post("/prices", json=body_of(), headers={}).status_code == 401


def test_m7_a_price_change_rebuilds_and_changes_values_without_withdrawing_flags(client, auth):
    ids = build(client, ["GGGGGGG"])
    def persistent():
        return [f for f in client.get("/flags", headers=auth).json() if f["kind"] == "distance_persistent"]

    before = persistent()
    assert len(before) == 1 and "estimated_value" not in before[0]
    first = client.post("/prices", json=body_of(), headers=auth)
    assert first.status_code == 201
    after = persistent()
    assert [f["id"] for f in after] == [before[0]["id"]] and after[0]["status"] == before[0]["status"]
    km = after[0]["unexplained_km"]
    assert after[0]["estimated_value"] == round(km / 18.0 * 100.0, 2) and after[0]["value_basis"] == "km_at_car_figure"
    client.post("/prices", json=body_of(price_per_unit=120.0, effective_from="2026-10-15"), headers=auth)
    changed = persistent()
    assert changed[0]["id"] == before[0]["id"] and changed[0]["estimated_value"] == round(km / 18.0 * 120.0, 2)
    everything = client.get("/flags", headers=auth).json()
    assert all(f["withdrawn_reason"] is None and f["status"] != "withdrawn" for f in everything)
    preview = client.post("/settings/preview", json={"persistence_days": 3}, headers=auth).json()
    assert preview["flags_added"] == 0 and preview["flags_withdrawn"] == 0 and preview["flags_changed"] == 0
    assert client.get("/flags", headers=auth).json() == everything
    newest = max(client.get("/prices", headers=auth).json(), key=lambda p: p["id"])
    assert client.delete(f"/prices/{newest['id']}", headers=auth).status_code == 204
    back = persistent()
    assert back[0]["estimated_value"] == round(km / 18.0 * 100.0, 2) and back[0]["status"] != "withdrawn"
    for row in client.get("/prices", headers=auth).json():
        assert client.delete(f"/prices/{row['id']}", headers=auth).status_code == 204
    assert "estimated_value" not in keys_of(client.get("/flags", headers=auth).json())
    assert persistent()[0]["id"] == before[0]["id"] and ids


def test_m8_a_hybrid_has_no_value_and_a_watch_row_is_valued_but_never_summed(client, auth):
    flagged = api_car(client, [100.0] * 26 + [86.0] * 4, registration="KA01AA0001")
    watch = api_car(client, [93.0] * 30, registration="KA01AA0002")
    with client.session_factory() as s:
        owner = owner_of(s)
        hybrid = add_car(s, owner, "KA01HY0003", "hybrid", 20.0)
        s.commit()
        hybrid_id = hybrid.id
    assert client.post("/prices", json=body_of(), headers=auth).status_code == 201
    body = report(client, auth)
    by_id = {c["vehicle_id"]: c for c in body["cars"]}
    assert by_id[flagged]["flagged"] is True and by_id[flagged]["estimated_value"] > 0
    row = by_id[watch]["watch"][0]
    assert row["estimated_value"] is not None and row["estimated_value"] > 0 and row["value_currency"] == "INR"
    assert by_id[watch]["estimated_value"] is None and by_id[watch]["flagged"] is False
    assert body["headline"]["estimated_value_total"] == by_id[flagged]["estimated_value"]
    assert by_id[hybrid_id]["estimated_value"] is None
    assert stored(client, hybrid_id) == []


def test_m8_a_hybrid_car_flag_has_no_value(client, auth):
    with client.session_factory() as s:
        owner = owner_of(s)
        car = distance_car(s, owner, "KA01HY0001", "hybrid", 20.0)
        put_price(s, owner, "petrol", 100.0)
        rebuild(s, owner.id, {car.id}, None, NOW, "data_changed")
        s.commit()
        vid = car.id
    flags = stored(client, vid)
    assert flags and all(f.estimated_value is None and "Estimate at your" not in f.explanation for f in flags)


def test_m8_a_held_flag_has_a_value_and_never_enters_a_total(client, auth):
    ids = mixed_fleet(client, [(100.0, 100.0)] * 4 + [(100.0, 88.0)] * 4 + [(100.0, 100.0)] + [(100.0, 0.0)] * 3,
                      [(100.0, 100.0)] * 9 + [(100.0, 0.0)] * 3)
    assert client.post("/prices", json=body_of(), headers=auth).status_code == 201
    body = report(client, auth)
    first = next(c for c in body["cars"] if c["vehicle_id"] == ids[0])
    held = first["held"][0]
    assert held["suppressed_by_notice"] and held["estimated_value"] is not None and held["estimated_value"] > 0
    own = [f["estimated_value"] for f in first["flags"]]
    assert first["estimated_value"] == round(sum(own), 2)
    assert body["headline"]["estimated_value_total"] == first["estimated_value"]
    only = next(c for c in body["cars"] if c["vehicle_id"] == ids[1])
    assert only["held"] and only["flags"] == [] and only["estimated_value"] is None


def test_m9_owner_b_never_sees_owner_a_prices_or_values(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    build(client, ["GGGG"])
    build(client, ["GGGG"], owner_name="B Cabs")
    client.post("/prices", json=body_of(), headers=auth)
    assert client.get("/prices", headers=other).json() == []
    assert "estimated_value" in keys_of(report(client, auth))
    b_report = report(client, other)
    assert "estimated_value" not in keys_of(b_report) and b_report["headline"]["estimated_value_total"] is None
    assert "estimated_value" not in keys_of(client.get("/flags", headers=other).json())
    assert client.post("/prices", json=body_of(currency="USD"), headers=other).status_code == 201


def test_m10_interface_unit_from_type_body_unit_refused_hybrid_refused_future_date_accepted(client, auth):
    for etype, unit in (("petrol", "litre"), ("diesel", "litre"), ("cng", "kg"), ("ev", "kWh")):
        response = client.post("/prices", json=body_of(energy_type=etype), headers=auth)
        assert response.status_code == 201 and response.json()["unit"] == unit
        assert set(response.json()) == {"id", "energy_type", "unit", "price_per_unit", "currency", "effective_from", "note", "created_at"}
    assert client.post("/prices", json=body_of(unit="litre", effective_from="2026-10-02"), headers=auth).status_code == 422
    assert client.post("/prices", json=body_of(energy_type="hybrid"), headers=auth).status_code == 422
    assert client.post("/prices", json=body_of(energy_type="lpg"), headers=auth).status_code == 422
    assert client.post("/prices", json=body_of(effective_from="2031-01-01"), headers=auth).status_code == 201
    listed = client.get("/prices", headers=auth).json()
    keys = [(p["energy_type"], p["effective_from"]) for p in listed]
    assert keys == sorted(keys)
    other = make_owner(client, "B Cabs", "token-b")
    assert client.get("/prices", headers=other).json() == []
    victim = listed[0]["id"]
    assert client.delete(f"/prices/{victim}", headers=auth).status_code == 204
    assert victim not in [p["id"] for p in client.get("/prices", headers=auth).json()]


def test_m10_a_future_price_is_not_used_for_an_earlier_flag(client, auth):
    build(client, ["GGGG"])
    client.post("/prices", json=body_of(effective_from="2031-01-01"), headers=auth)
    flag = client.get("/flags", headers=auth).json()[0]
    assert "estimated_value" not in flag
    client.post("/prices", json=body_of(price_per_unit=90.0, effective_from="2026-10-01"), headers=auth)
    flag = client.get("/flags", headers=auth).json()[0]
    assert flag["estimated_value"] == round(48.0 / 18.0 * 90.0, 2)


def test_m11_an_ev_estimate_says_the_price_is_the_wall_price_and_a_diesel_one_does_not(client, auth):
    with client.session_factory() as s:
        owner = owner_of(s)
        ev = distance_car(s, owner, "KA01EV0001", "ev", 6.0)
        diesel = distance_car(s, owner, "KA02DD0002", "diesel", 14.0)
        put_price(s, owner, "ev", 10.0)
        put_price(s, owner, "diesel", 90.0)
        rebuild(s, owner.id, {ev.id, diesel.id}, None, NOW, "data_changed")
        s.commit()
        e = s.scalars(select(Flag).where(Flag.vehicle_id == ev.id, Flag.kind == "distance_persistent")).one()
        d = s.scalars(select(Flag).where(Flag.vehicle_id == diesel.id, Flag.kind == "distance_persistent")).one()
    assert "The price is taken as the wall price (charger or meter), not the battery." in e.explanation
    assert e.facts["price_basis"] == "wall" and e.facts["value_unit"] == "kWh"
    assert e.estimated_value == round(56.0 / 6.0 * 1.12 * 10.0, 2)
    assert "wall price" not in d.explanation and "price_basis" not in d.facts
    assert numbers(e.explanation) <= fact_numbers(e.facts) and numbers(d.explanation) <= fact_numbers(d.facts)


def test_m12_km_wording_names_the_source_and_measured_energy_has_neither_sentence(client, auth):
    with client.session_factory() as s:
        owner = owner_of(s)
        car = distance_car(s, owner, "KA01AA0001", efficiency=14.0)
        gapped = add_car(s, owner, "KA02DD0002", "diesel", 16.0)
        gap_windows(s, owner, gapped)
        put_price(s, owner, "petrol", 100.0)
        put_price(s, owner, "diesel", 90.0)
        rebuild(s, owner.id, {car.id}, None, NOW, "data_changed")
        flag_pass(s, owner)
        s.commit()
        km = s.scalars(select(Flag).where(Flag.vehicle_id == car.id, Flag.kind == "distance_persistent")).one()
        energy = s.scalars(select(Flag).where(Flag.kind == "energy_gap")).one()
    assert "Estimated from the car's efficiency: 56.0 km at 14.0 km/l (model figure)." in km.explanation
    assert km.facts["value_efficiency_source"] == "model"
    assert "Estimated from the car's efficiency" not in energy.explanation
    assert "own history" not in energy.explanation and "model figure" not in energy.explanation
    assert "value_efficiency_source" not in energy.facts


def test_m13_report_order_flagged_by_value_then_held_only_then_the_rest(client, auth):
    with client.session_factory() as s:
        owner = owner_of(s)
        held_only = distance_car(s, owner, "KA01AA0001", letters="OOOO")
        low = distance_car(s, owner, "KA02AA0002", efficiency=36.0)
        high = distance_car(s, owner, "KA03AA0003", efficiency=18.0)
        quiet = distance_car(s, owner, "KA04AA0004", letters="OOOO")
        put_price(s, owner, "petrol", 100.0)
        rebuild(s, owner.id, {held_only.id, low.id, high.id, quiet.id}, None, NOW, "data_changed")
        template = s.scalars(select(Flag).where(Flag.vehicle_id == high.id)).first()
        s.add(
            Flag(
                owner_id=owner.id,
                vehicle_id=held_only.id,
                kind=template.kind,
                status="open",
                first_as_of=template.first_as_of,
                last_as_of=template.last_as_of,
                window_start=template.window_start,
                window_end=template.window_end,
                unexplained_km=template.unexplained_km,
                evidence_days=template.evidence_days,
                evidence_windows=[],
                evidence_events=[],
                code=template.code,
                facts={},
                explanation="held",
                suppressed_by_notice=True,
                held_state="held",
                raised_at=NOW,
                updated_at=NOW,
                tier="flag",
                estimated_value=900.0,
                value_currency="INR",
                value_basis="km_at_car_figure",
            )
        )
        s.commit()
        ids = [held_only.id, low.id, high.id, quiet.id]
    body = report(client, auth)
    assert [c["vehicle_id"] for c in body["cars"]] == [ids[2], ids[1], ids[0], ids[3]]
    by_id = {c["vehicle_id"]: c for c in body["cars"]}
    assert by_id[ids[0]]["held"][0]["estimated_value"] == 900.0
    assert by_id[ids[0]]["estimated_value"] is None
    total = by_id[ids[2]]["estimated_value"] + by_id[ids[1]]["estimated_value"]
    assert body["headline"]["estimated_value_total"] == round(total, 2)
    assert by_id[ids[2]]["estimated_value"] > by_id[ids[1]]["estimated_value"]


def test_m14_every_number_in_every_explanation_that_carries_money_is_in_the_facts(client, auth):
    with client.session_factory() as s:
        owner = owner_of(s)
        ev = distance_car(s, owner, "KA01EV0001", "ev", 6.0)
        petrol = distance_car(s, owner, "KA02PP0002", "petrol", 14.0)
        cng = distance_car(s, owner, "KA03CC0003", "cng", 12.0)
        gapped = add_car(s, owner, "KA04DD0004", "diesel", 16.0)
        gap_windows(s, owner, gapped)
        for kind, price in (("ev", 10.0), ("petrol", 100.0), ("cng", 55.5), ("diesel", 90.0)):
            put_price(s, owner, kind, price)
        rebuild(s, owner.id, {ev.id, petrol.id, cng.id}, None, NOW, "data_changed")
        flag_pass(s, owner)
        s.commit()
    flags = client.get("/flags", headers=auth).json()
    valued = [f for f in flags if "estimated_value" in f]
    assert len(valued) >= 4
    for row in valued:
        detail = client.get(f"/flags/{row['id']}", headers=auth).json()
        assert "Estimate at your recorded price" in detail["explanation"]
        assert numbers(detail["explanation"]) <= fact_numbers(detail["facts"])


def test_m_reading_the_report_with_prices_writes_nothing(client, auth):
    from sqlalchemy import func as f

    from app.db import Base

    build(client, ["GGGG", "OOOO"])
    client.post("/prices", json=body_of(), headers=auth)

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(f.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    first = report(client, auth)
    client.get("/prices", headers=auth)
    client.get("/flags", headers=auth)
    assert counts() == before and first == report(client, auth)


def test_m_held_high_fleet_total_is_still_null_without_prices(client, auth):
    held_high_fleet(client)
    assert report(client, auth)["headline"]["estimated_value_total"] is None
