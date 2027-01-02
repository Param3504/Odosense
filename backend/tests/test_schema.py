from datetime import datetime

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from app.models import (
    Device,
    EnergyEvent,
    EnergyLevel,
    GpsTrip,
    OdometerReading,
    Owner,
    Vehicle,
)

DATA_TABLES = (
    "vehicles",
    "devices",
    "flag_history",
    "energy_time_meanings",
    "drivers",
    "odometer_readings",
    "gps_trips",
    "energy_events",
    "energy_levels",
    "trip_sources",
    "uploads",
    "upload_issues",
    "upload_refusals",
    "upload_rejections",
    "unknown_plates",
    "retirement_notices",
    "rejection_dismissals",
    "energy_event_field_reviews",
    "device_seen",
    "baseline_checks",
    "standby_notes",
    "energy_not_counted",
    "odometer_step_resets",
    "odometer_step_results",
    "trip_reviews",
    "trip_results",
    "energy_prices",
    "decision_log",
    "baseline_confirmations",
    "reference_proposals",
    "own_references",
    "energy_event_full_reviews",
    "energy_event_odometer_reviews",
    "energy_event_time_reviews",
    "vehicle_events",
    "reconciliation_intervals",
    "daily_reconciliations",
    "day_revisions",
    "energy_windows",
    "energy_event_results",
    "energy_event_reviews",
    "energy_notices",
    "owner_settings",
    "flags",
    "fleet_notices",
    "steady_ratios",
    "steady_ratio_confirmations",
    "vehicle_aliases",
    "registration_matches",
    "odometer_reading_reviews",
    "odometer_reading_results",
    "hold_marks",
    "peer_comparisons",
    "row_conflicts",
    "trip_figure_reviews",
    "odometer_silences",
    "trip_overlaps",
    "device_overlap_notes",
    "trip_primary_devices",
)


def make_owner(session):
    owner = Owner(name="Test Cabs")
    session.add(owner)
    session.flush()
    return owner


def make_vehicle(session, owner, registration="KA01AB1234", energy_type="petrol", efficiency=18.0, unit="km/l"):
    vehicle = Vehicle(
        owner_id=owner.id,
        registration=registration,
        model="Test model",
        energy_type=energy_type,
        baseline_efficiency=efficiency,
        efficiency_unit=unit,
    )
    session.add(vehicle)
    session.flush()
    return vehicle


def test_all_tables_exist(session):
    names = set(inspect(session.get_bind()).get_table_names())
    assert set(DATA_TABLES) | {"owners"} <= names


def test_every_data_table_carries_owner_id(session):
    inspector = inspect(session.get_bind())
    for table in DATA_TABLES:
        columns = {c["name"] for c in inspector.get_columns(table)}
        assert "owner_id" in columns


def test_petrol_vehicle_roundtrip(session):
    owner = make_owner(session)
    vehicle = make_vehicle(session, owner)
    session.add_all(
        [
            OdometerReading(
                owner_id=owner.id,
                vehicle_id=vehicle.id,
                recorded_at=datetime(2026, 1, 1, 6),
                reading_km=10000.0,
            ),
            GpsTrip(
                owner_id=owner.id,
                vehicle_id=vehicle.id,
                started_at=datetime(2026, 1, 1, 7),
                ended_at=datetime(2026, 1, 1, 8),
                distance_km=22.5,
                source="platform",
            ),
            EnergyEvent(
                owner_id=owner.id,
                vehicle_id=vehicle.id,
                occurred_at=datetime(2026, 1, 1, 9),
                event_type="refuel",
                energy_type="petrol",
                quantity=20.0,
                unit="litre",
                amount=2000.0,
            ),
        ]
    )
    session.commit()

    stored = session.scalars(select(Vehicle)).one()
    assert stored.owner.name == "Test Cabs"
    assert session.scalars(select(GpsTrip)).one().distance_km == 22.5
    assert session.scalars(select(EnergyEvent)).one().unit == "litre"


def test_ev_and_cng_use_the_same_tables(session):
    owner = make_owner(session)
    ev = make_vehicle(session, owner, "KA02EV0001", "ev", 6.5, "km/kWh")
    cng = make_vehicle(session, owner, "KA03CG0002", "cng", 22.0, "km/kg")
    session.add_all(
        [
            EnergyEvent(
                owner_id=owner.id,
                vehicle_id=ev.id,
                occurred_at=datetime(2026, 1, 2, 22),
                event_type="charge",
                energy_type="ev",
                quantity=38.0,
                unit="kWh",
            ),
            EnergyEvent(
                owner_id=owner.id,
                vehicle_id=cng.id,
                occurred_at=datetime(2026, 1, 2, 10),
                event_type="refuel",
                energy_type="cng",
                quantity=9.5,
                unit="kg",
                amount=855.0,
            ),
        ]
    )
    session.commit()

    units = {e.unit for e in session.scalars(select(EnergyEvent))}
    assert units == {"kWh", "kg"}


def test_chip_readings_link_to_a_device(session):
    owner = make_owner(session)
    vehicle = make_vehicle(session, owner)
    device = Device(
        owner_id=owner.id,
        vehicle_id=vehicle.id,
        kind="obd",
        serial="CHIP-0001",
        installed_at=datetime(2026, 1, 1),
    )
    session.add(device)
    session.flush()
    session.add_all(
        [
            OdometerReading(
                owner_id=owner.id,
                vehicle_id=vehicle.id,
                device_id=device.id,
                recorded_at=datetime(2026, 1, 3, 6),
                reading_km=10120.4,
                source="chip",
            ),
            EnergyLevel(
                owner_id=owner.id,
                vehicle_id=vehicle.id,
                device_id=device.id,
                recorded_at=datetime(2026, 1, 3, 6),
                level=31.5,
                unit="litre",
            ),
        ]
    )
    session.commit()

    reading = session.scalars(select(OdometerReading)).one()
    level = session.scalars(select(EnergyLevel)).one()
    assert reading.device_id == device.id and reading.source == "chip"
    assert level.source == "chip" and level.unit == "litre"


def test_registration_is_unique_per_owner(session):
    owner = make_owner(session)
    make_vehicle(session, owner)
    with pytest.raises(IntegrityError):
        make_vehicle(session, owner)


def test_device_serial_is_unique(session):
    owner = make_owner(session)
    for _ in range(2):
        session.add(Device(owner_id=owner.id, kind="obd", serial="CHIP-0001"))
    with pytest.raises(IntegrityError):
        session.commit()


def test_l1_columns_for_charge_levels_and_short_windows_exist(session):
    inspector = inspect(session.get_bind())
    events = {c["name"] for c in inspector.get_columns("energy_events")}
    windows = {c["name"] for c in inspector.get_columns("energy_windows")}
    assert "charge_level_pct" in events
    assert {"rounding_qty", "level_start_pct", "level_end_pct", "level_uncertainty_qty", "joined_windows"} <= windows
    vehicles = {c["name"] for c in inspector.get_columns("vehicles")}
    assert "registration_key" in vehicles
