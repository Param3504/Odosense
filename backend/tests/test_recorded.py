from datetime import date, datetime

import pytest
from sqlalchemy import select

from app.models import DailyReconciliation, EnergyEvent, EnergyPrice
from app.routers import summary as summary_router
from test_energy import add_event
from test_report import build
from test_summary import summary
from test_upload import auth


def price(session, owner, value=100.0, since=date(2026, 1, 1), etype="petrol", unit="litre"):
    session.add(
        EnergyPrice(
            owner_id=owner.id, energy_type=etype, unit=unit, price_per_unit=value,
            currency="INR", effective_from=since, created_at=datetime(2026, 1, 1),
        )
    )


def fills(session, owner, car):
    car.capacity_qty = 40
    add_event(session, owner, car, datetime(2026, 11, 1, 20), 30, odo=1100)
    add_event(session, owner, car, datetime(2026, 11, 2, 20), 90, odo=1200)
    add_event(session, owner, car, datetime(2026, 11, 4, 20), 5, full=False, odo=1400)
    add_event(session, owner, car, datetime(2027, 6, 1, 20), 7)


def priced_fills(session, owner, car):
    fills(session, owner, car)
    price(session, owner)


def test_ai1_recorded_quantity_is_the_sum_of_uploaded_events_with_held_ones_marked(client, auth, monkeypatch):
    build(client, [("OOOOO", fills)])
    monkeypatch.setattr(summary_router, "now_ist", lambda: datetime(2026, 12, 21, 9))
    body = summary(client, auth, start="2026-11-01", end="2027-07-01")
    entry = body["cars"][0]["recorded"][0]
    assert (entry["events"], entry["quantity"], entry["held_events"], entry["held_quantity"]) == (3, 125.0, 1, 90.0)
    assert entry["unit"] == "litre" and body["totals"]["recorded"][0]["quantity"] == 125.0


def test_ai2_ev_wall_and_battery_are_apart_and_no_unit_is_added_to_another(client, auth):
    def ev(session, owner, car):
        car.energy_type, car.baseline_efficiency, car.efficiency_unit = "ev", 6, "km/kWh"
        for day, point in ((1, "wall"), (2, "battery")):
            add_event(session, owner, car, datetime(2026, 11, day, 20), 20, etype="ev", unit="kWh")
            session.scalars(select(EnergyEvent).order_by(EnergyEvent.id.desc())).first().measure_point = point
        price(session, owner, 10.0, etype="ev", unit="kWh")

    build(client, [("OOO", ev), ("OOO", fills)])
    body = summary(client, auth, start="2026-11-01", end="2026-11-10")
    entries = {(e["unit"], e["measure_point"]): e for e in body["totals"]["recorded"]}
    assert set(entries) == {("kWh", "wall"), ("kWh", "battery"), ("litre", None)}
    assert entries[("kWh", "wall")]["value"] == 200.0
    assert entries[("kWh", "battery")]["value"] is None
    assert entries[("kWh", "battery")]["quantity"] == 20.0


def test_ai3_value_needs_a_price_for_every_event_that_is_not_held(client, auth):
    build(client, [("OOOOO", priced_fills)])
    entry = summary(client, auth, start="2026-11-01", end="2026-11-10")["cars"][0]["recorded"][0]
    assert entry["value"] == pytest.approx(35 * 100.0) and entry["currency"] == "INR"
    assert entry["unpriced_events"] == 0
    with client.session_factory() as s:
        s.scalars(select(EnergyPrice)).one().effective_from = date(2026, 11, 3)
        s.commit()
    body = summary(client, auth, start="2026-11-01", end="2026-11-10")
    for entry in (body["cars"][0]["recorded"][0], body["totals"]["recorded"][0]):
        assert entry["value"] is None and entry["unpriced_events"] == 1


def test_ai4_a_car_with_a_fill_and_no_day_rows_is_listed(client, auth):
    ids = build(client, ["OOO", "OOO"])
    with client.session_factory() as s:
        for row in s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == ids[1])):
            s.delete(row)
        first = s.scalars(select(EnergyEvent)).first()
        assert first is None
        s.add(
            EnergyEvent(
                owner_id=1, vehicle_id=ids[1], occurred_at=datetime(2026, 11, 20, 9), event_type="refuel",
                energy_type="petrol", is_full=True, quantity=11, unit="litre", source="manual",
            )
        )
        s.commit()
    body = summary(client, auth)
    assert body["end"] == "2026-11-20"
    car = next(c for c in body["cars"] if c["vehicle_id"] == ids[1])
    assert car["recorded"][0]["quantity"] == 11 and car["days"]["with_rows"] == 0
    assert car["distance"]["gps_km"] is None and body["totals"]["cars"] == 1


def test_ai5_last_month_is_the_calendar_month_before_today(client, auth, monkeypatch):
    build(client, [("OOOOO", fills)])
    monkeypatch.setattr(summary_router, "now_ist", lambda: datetime(2027, 1, 5, 9))
    body = summary(client, auth, period="last_month")
    assert (body["period"], body["start"], body["end"], body["days_in_period"]) == (
        "last_month", "2026-12-01", "2026-12-31", 31,
    )
    assert body["cars"] == [] and body["totals"]["recorded"] == []
    for params in ({"end": "2026-12-31"}, {"start": "2026-12-01", "end": "2026-12-31"}, {"start": "2026-12-01"}):
        response = client.get("/fleet/summary", params={"period": "last_month", **params}, headers=auth)
        assert response.status_code == 422
