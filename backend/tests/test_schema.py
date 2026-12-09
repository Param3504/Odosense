from datetime import datetime

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from app.models import FuelFill, GpsTrip, OdometerReading, Owner, Vehicle


def test_all_tables_exist(session):
    names = set(inspect(session.get_bind()).get_table_names())
    assert {
        "owners",
        "vehicles",
        "drivers",
        "odometer_readings",
        "gps_trips",
        "fuel_fills",
    } <= names


def test_every_data_table_carries_owner_id(session):
    inspector = inspect(session.get_bind())
    for table in ("vehicles", "drivers", "odometer_readings", "gps_trips", "fuel_fills"):
        columns = {c["name"] for c in inspector.get_columns(table)}
        assert "owner_id" in columns


def test_vehicle_roundtrip_with_readings(session):
    owner = Owner(name="Test Cabs")
    session.add(owner)
    session.flush()
    vehicle = Vehicle(
        owner_id=owner.id,
        registration="KA01AB1234",
        model="Swift Dzire",
        fuel_type="petrol",
        baseline_kmpl=18.0,
    )
    session.add(vehicle)
    session.flush()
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
            ),
            FuelFill(
                owner_id=owner.id,
                vehicle_id=vehicle.id,
                filled_at=datetime(2026, 1, 1, 9),
                litres=20.0,
                amount=2000.0,
            ),
        ]
    )
    session.commit()

    stored = session.scalars(select(Vehicle)).one()
    assert stored.registration == "KA01AB1234"
    assert stored.owner.name == "Test Cabs"
    assert session.scalars(select(GpsTrip)).one().distance_km == 22.5


def test_registration_is_unique_per_owner(session):
    owner = Owner(name="Test Cabs")
    session.add(owner)
    session.flush()
    for _ in range(2):
        session.add(
            Vehicle(
                owner_id=owner.id,
                registration="KA01AB1234",
                model="Swift Dzire",
                fuel_type="petrol",
                baseline_kmpl=18.0,
            )
        )
    with pytest.raises(IntegrityError):
        session.commit()
