from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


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
    fuel_type: Mapped[str] = mapped_column(String(16))
    baseline_kmpl: Mapped[float] = mapped_column(Float)

    owner: Mapped[Owner] = relationship(back_populates="vehicles")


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
    started_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime] = mapped_column(DateTime)
    distance_km: Mapped[float] = mapped_column(Float)


class FuelFill(Base):
    __tablename__ = "fuel_fills"
    __table_args__ = (Index("ix_fuel_vehicle_time", "vehicle_id", "filled_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    filled_at: Mapped[datetime] = mapped_column(DateTime)
    litres: Mapped[float] = mapped_column(Float)
    amount: Mapped[float] = mapped_column(Float)
    odometer_km: Mapped[float | None] = mapped_column(Float, nullable=True)
