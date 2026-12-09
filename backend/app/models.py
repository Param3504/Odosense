from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

ENERGY_TYPES = ("petrol", "diesel", "cng", "ev", "hybrid")
ENERGY_UNITS = ("litre", "kg", "kWh")
EFFICIENCY_UNITS = ("km/l", "km/kg", "km/kWh")
READING_SOURCES = ("manual", "chip", "import")


class Owner(Base):
    __tablename__ = "owners"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))

    vehicles: Mapped[list["Vehicle"]] = relationship(back_populates="owner")


class Vehicle(Base):
    __tablename__ = "vehicles"
    __table_args__ = (UniqueConstraint("owner_id", "registration"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    registration: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(80))
    energy_type: Mapped[str] = mapped_column(String(16))
    baseline_efficiency: Mapped[float] = mapped_column(Float)
    efficiency_unit: Mapped[str] = mapped_column(String(16))

    owner: Mapped[Owner] = relationship(back_populates="vehicles")


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (UniqueConstraint("serial"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(24))
    serial: Mapped[str] = mapped_column(String(64))
    installed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Driver(Base):
    __tablename__ = "drivers"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))


class OdometerReading(Base):
    __tablename__ = "odometer_readings"
    __table_args__ = (Index("ix_odo_vehicle_time", "vehicle_id", "recorded_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime)
    reading_km: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(16), default="manual")


class GpsTrip(Base):
    __tablename__ = "gps_trips"
    __table_args__ = (Index("ix_trip_vehicle_start", "vehicle_id", "started_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    driver_id: Mapped[int | None] = mapped_column(ForeignKey("drivers.id"), nullable=True)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime] = mapped_column(DateTime)
    distance_km: Mapped[float] = mapped_column(Float)


class EnergyEvent(Base):
    __tablename__ = "energy_events"
    __table_args__ = (Index("ix_energy_vehicle_time", "vehicle_id", "occurred_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime)
    event_type: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(8))
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    odometer_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="manual")


class EnergyLevel(Base):
    __tablename__ = "energy_levels"
    __table_args__ = (Index("ix_level_vehicle_time", "vehicle_id", "recorded_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime)
    level: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(16), default="chip")
