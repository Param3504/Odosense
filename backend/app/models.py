from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.registration import registration_key

ENERGY_TYPES = ("petrol", "diesel", "cng", "ev", "hybrid")
ENERGY_UNITS = ("litre", "kg", "kWh")
EFFICIENCY_UNITS = ("km/l", "km/kg", "km/kWh")
READING_SOURCES = ("manual", "chip", "import")
COVERAGES = ("all_movement", "paid_only")
UNIT_FOR_ENERGY_TYPE = {"petrol": "litre", "diesel": "litre", "cng": "kg", "ev": "kWh"}
UNIT_FOR_EFFICIENCY = {"km/l": "litre", "km/kg": "kg", "km/kWh": "kWh"}


class Owner(Base):
    __tablename__ = "owners"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    last_rebuilt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    vehicles: Mapped[list["Vehicle"]] = relationship(back_populates="owner")


class Vehicle(Base):
    __tablename__ = "vehicles"
    __table_args__ = (
        UniqueConstraint("owner_id", "registration"),
        UniqueConstraint("owner_id", "registration_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    registration: Mapped[str] = mapped_column(String(32))
    registration_key: Mapped[str] = mapped_column(
        String(32), default=lambda context: registration_key(context.get_current_parameters()["registration"])
    )
    model: Mapped[str] = mapped_column(String(80))
    energy_type: Mapped[str] = mapped_column(String(16))
    baseline_efficiency: Mapped[float] = mapped_column(Float)
    efficiency_unit: Mapped[str] = mapped_column(String(16))
    odometer_max_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    odometer_resolution_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    capacity_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    retired_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    retired_note: Mapped[str | None] = mapped_column(String(200), nullable=True)

    owner: Mapped[Owner] = relationship(back_populates="vehicles")


class VehicleAlias(Base):
    __tablename__ = "vehicle_aliases"
    __table_args__ = (UniqueConstraint("owner_id", "alias_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    alias_key: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    effective_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    typed: Mapped[str | None] = mapped_column(String(40), nullable=True)


class RegistrationMatch(Base):
    __tablename__ = "registration_matches"
    __table_args__ = (UniqueConstraint("owner_id", "registration_key", "candidate_vehicle_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    registration_key: Mapped[str] = mapped_column(String(32))
    raw_registration: Mapped[str] = mapped_column(String(32))
    candidate_vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    rows_held: Mapped[int] = mapped_column(default=0)
    first_upload_id: Mapped[int | None] = mapped_column(ForeignKey("uploads.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)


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
    __table_args__ = (
        Index("ix_odo_vehicle_time", "vehicle_id", "recorded_at"),
        UniqueConstraint("vehicle_id", "source", "recorded_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime)
    reading_km: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(16), default="manual")


class GpsTrip(Base):
    __tablename__ = "gps_trips"
    __table_args__ = (
        Index("ix_trip_vehicle_start", "vehicle_id", "started_at"),
        UniqueConstraint("vehicle_id", "source", "started_at", "ended_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    driver_id: Mapped[int | None] = mapped_column(ForeignKey("drivers.id"), nullable=True)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime] = mapped_column(DateTime)
    distance_km: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(32))


class EnergyEvent(Base):
    __tablename__ = "energy_events"
    __table_args__ = (
        Index("ix_energy_vehicle_time", "vehicle_id", "occurred_at"),
        UniqueConstraint("vehicle_id", "source", "occurred_at", "event_type", "energy_type"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime)
    event_type: Mapped[str] = mapped_column(String(16))
    energy_type: Mapped[str] = mapped_column(String(16))
    is_full: Mapped[bool] = mapped_column(Boolean, default=True)
    measure_point: Mapped[str | None] = mapped_column(String(8), nullable=True)
    quantity: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(8))
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    odometer_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    charge_level_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    type_stated: Mapped[bool] = mapped_column(Boolean, default=False)
    full_stated: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="manual")
    session_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    time_stated: Mapped[bool] = mapped_column(Boolean, default=True)


class EnergyTimeMeaning(Base):
    __tablename__ = "energy_time_meanings"
    __table_args__ = (UniqueConstraint("owner_id", "source"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    source: Mapped[str] = mapped_column(String(16))
    meaning: Mapped[str] = mapped_column(String(12))
    lag_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    set_at: Mapped[datetime] = mapped_column(DateTime)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class EnergyNotCounted(Base):
    __tablename__ = "energy_not_counted"
    __table_args__ = (
        UniqueConstraint("vehicle_id", "source", "occurred_at", "event_type", "energy_type", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime)
    event_type: Mapped[str] = mapped_column(String(16))
    energy_type: Mapped[str] = mapped_column(String(16))
    measure_point: Mapped[str | None] = mapped_column(String(8), nullable=True)
    quantity: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(12))
    source: Mapped[str] = mapped_column(String(16), default="manual")
    upload_id: Mapped[int | None] = mapped_column(ForeignKey("uploads.id"), nullable=True)
    row_number: Mapped[int | None] = mapped_column(nullable=True)
    counted_event_id: Mapped[int | None] = mapped_column(ForeignKey("energy_events.id"), nullable=True)
    session_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    time_stated: Mapped[bool] = mapped_column(Boolean, default=True)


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


class TripSource(Base):
    __tablename__ = "trip_sources"
    __table_args__ = (UniqueConstraint("owner_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    name: Mapped[str] = mapped_column(String(32))
    coverage: Mapped[str] = mapped_column(String(16))
    priority: Mapped[int] = mapped_column(default=100)


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime)
    rows_total: Mapped[int] = mapped_column(default=0)
    rows_loaded: Mapped[int] = mapped_column(default=0)
    rows_duplicate: Mapped[int] = mapped_column(default=0)
    rows_rejected: Mapped[int] = mapped_column(default=0)
    rows_overlap: Mapped[int] = mapped_column(default=0)
    rows_matched: Mapped[int] = mapped_column(default=0)
    rows_held: Mapped[int] = mapped_column(default=0)
    rows_not_counted: Mapped[int] = mapped_column(default=0)
    rows_conflict: Mapped[int] = mapped_column(default=0)
    status_column: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    dates_first: Mapped[date | None] = mapped_column(Date, nullable=True)
    dates_last: Mapped[date | None] = mapped_column(Date, nullable=True)
    numbers_read: Mapped[str | None] = mapped_column(Text, nullable=True)
    fills_read: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    car_refusals: Mapped[list | None] = mapped_column(JSON, nullable=True)
    rebuild_state: Mapped[str] = mapped_column(String(8), default="done")
    rebuilt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rebuild_error: Mapped[str | None] = mapped_column(String(80), nullable=True)


class UploadRefusal(Base):
    __tablename__ = "upload_refusals"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    refused_at: Mapped[datetime] = mapped_column(DateTime)
    status_code: Mapped[int] = mapped_column()
    code: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)
    column: Mapped[str | None] = mapped_column(String(64), nullable=True)
    line: Mapped[int | None] = mapped_column(nullable=True)
    value: Mapped[str | None] = mapped_column(String(80), nullable=True)
    accepted: Mapped[str | None] = mapped_column(Text, nullable=True)


class UploadRejection(Base):
    __tablename__ = "upload_rejections"
    __table_args__ = (Index("ix_rejection_key", "owner_id", "kind", "row_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    upload_id: Mapped[int] = mapped_column(ForeignKey("uploads.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    line: Mapped[int] = mapped_column()
    code: Mapped[str] = mapped_column(String(24))
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"), nullable=True)
    unknown_plate_id: Mapped[int | None] = mapped_column(ForeignKey("unknown_plates.id"), nullable=True)
    plate: Mapped[str | None] = mapped_column(String(32), nullable=True)
    row_key: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    km: Mapped[float | None] = mapped_column(Float, nullable=True)
    occurred_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    state: Mapped[str] = mapped_column(String(12), default="open")
    cleared_upload_id: Mapped[int | None] = mapped_column(nullable=True)
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class RejectionDismissal(Base):
    __tablename__ = "rejection_dismissals"
    __table_args__ = (UniqueConstraint("owner_id", "kind", "code", "who_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    code: Mapped[str] = mapped_column(String(24))
    who_key: Mapped[str] = mapped_column(String(40))
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"), nullable=True)
    plate_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rows_at_decision: Mapped[int] = mapped_column()
    max_unkeyed_per_upload: Mapped[int] = mapped_column()
    quantity: Mapped[dict] = mapped_column(JSON)
    km: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(DateTime)
    decision_id: Mapped[int | None] = mapped_column(nullable=True)
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class UnknownPlate(Base):
    __tablename__ = "unknown_plates"
    __table_args__ = (UniqueConstraint("owner_id", "plate_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    plate_key: Mapped[str] = mapped_column(String(32))
    plate: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(8), default="open")
    reopened: Mapped[bool] = mapped_column(Boolean, default=False)
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decision_id: Mapped[int | None] = mapped_column(nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime)


class RetirementNotice(Base):
    __tablename__ = "retirement_notices"
    __table_args__ = (UniqueConstraint("owner_id", "vehicle_id", "retired_on"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    retired_on: Mapped[date] = mapped_column(Date)
    state: Mapped[str] = mapped_column(String(8), default="ignored")
    rows_at_decision: Mapped[int] = mapped_column()
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime)
    decision_id: Mapped[int | None] = mapped_column(nullable=True)
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class UploadIssue(Base):
    __tablename__ = "upload_issues"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    upload_id: Mapped[int] = mapped_column(ForeignKey("uploads.id"), index=True)
    row_number: Mapped[int] = mapped_column()
    category: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)


class DeviceSeen(Base):
    __tablename__ = "device_seen"
    __table_args__ = (UniqueConstraint("device_id", "seen_on"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"))
    seen_on: Mapped[date] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(16), default="import")


class VehicleEvent(Base):
    __tablename__ = "vehicle_events"
    __table_args__ = (UniqueConstraint("vehicle_id", "kind", "effective_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    effective_at: Mapped[datetime] = mapped_column(DateTime)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    new_energy_type: Mapped[str | None] = mapped_column(String(8), nullable=True)
    new_baseline_efficiency: Mapped[float | None] = mapped_column(Float, nullable=True)
    new_efficiency_unit: Mapped[str | None] = mapped_column(String(8), nullable=True)


class ReconciliationInterval(Base):
    __tablename__ = "reconciliation_intervals"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    start_at: Mapped[datetime] = mapped_column(DateTime)
    end_at: Mapped[datetime] = mapped_column(DateTime)
    start_day: Mapped[date] = mapped_column(Date)
    end_day: Mapped[date] = mapped_column(Date)
    days: Mapped[int] = mapped_column()
    odo_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    gps_km: Mapped[float] = mapped_column(Float)
    gps_surplus_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    unexplained_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    excess_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    state: Mapped[str] = mapped_column(String(16))
    problem: Mapped[str] = mapped_column(String(24))
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    coverage: Mapped[str] = mapped_column(String(16))
    odometer_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    trip_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    crosscheck_km: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    steady_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)


class DailyReconciliation(Base):
    __tablename__ = "daily_reconciliations"
    __table_args__ = (UniqueConstraint("vehicle_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    day: Mapped[date] = mapped_column(Date)
    window_start: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    window_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    odo_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    gps_km: Mapped[float] = mapped_column(Float, default=0.0)
    gps_surplus_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    gps_apart_km: Mapped[float] = mapped_column(Float, default=0.0)
    unexplained_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    excess_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    state: Mapped[str] = mapped_column(String(16))
    problem: Mapped[str] = mapped_column(String(24), default="none")
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    coverage: Mapped[str] = mapped_column(String(16), default="none")
    odometer_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    trip_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    crosscheck_km: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    interval_id: Mapped[int | None] = mapped_column(
        ForeignKey("reconciliation_intervals.id"), nullable=True
    )
    energy_window_id: Mapped[int | None] = mapped_column(nullable=True)
    energy_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    counts_for_persistence: Mapped[bool] = mapped_column(Boolean, default=False)
    fleet_hold: Mapped[str | None] = mapped_column(String(16), nullable=True)
    settling: Mapped[bool] = mapped_column(Boolean, default=False)
    steady_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    revised_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revision_count: Mapped[int] = mapped_column(default=0)


class DayRevision(Base):
    __tablename__ = "day_revisions"
    __table_args__ = (Index("ix_revision_vehicle_day", "vehicle_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    day: Mapped[date] = mapped_column(Date)
    revised_at: Mapped[datetime] = mapped_column(DateTime)
    reason: Mapped[str] = mapped_column(String(24))
    old_state: Mapped[str] = mapped_column(String(16))
    new_state: Mapped[str] = mapped_column(String(16))
    old_problem: Mapped[str] = mapped_column(String(24))
    new_problem: Mapped[str] = mapped_column(String(24))
    old_odo_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    new_odo_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    old_gps_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    new_gps_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    old_unexplained_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    new_unexplained_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    old_trip_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_trip_source: Mapped[str | None] = mapped_column(String(32), nullable=True)


class EnergyWindow(Base):
    __tablename__ = "energy_windows"
    __table_args__ = (Index("ix_window_vehicle_open", "vehicle_id", "open_day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    energy_type: Mapped[str] = mapped_column(String(16))
    unit: Mapped[str] = mapped_column(String(8))
    measure_point: Mapped[str | None] = mapped_column(String(12), nullable=True)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    open_basis: Mapped[str] = mapped_column(String(16))
    open_day: Mapped[date] = mapped_column(Date)
    close_day: Mapped[date | None] = mapped_column(Date, nullable=True)
    event_ids: Mapped[list] = mapped_column(JSON, default=list)
    held_event_ids: Mapped[list] = mapped_column(JSON, default=list)
    used_qty: Mapped[float] = mapped_column(Float, default=0.0)
    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    uncertainty_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    boundary_estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    boundary_time_stated: Mapped[bool] = mapped_column(Boolean, default=True)
    boundary_sources: Mapped[list] = mapped_column(JSON, default=list)
    distance_basis: Mapped[str] = mapped_column(String(16), default="odometer")
    expected_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    expected_uncertainty_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    efficiency: Mapped[float | None] = mapped_column(Float, nullable=True)
    efficiency_unit: Mapped[str] = mapped_column(String(16))
    efficiency_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    gap_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    gap_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_estimate: Mapped[bool] = mapped_column(Boolean, default=False)
    state: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    no_distance: Mapped[bool] = mapped_column(Boolean, default=False)
    netted_with_id: Mapped[int | None] = mapped_column(nullable=True)
    net_gap_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_state: Mapped[str | None] = mapped_column(String(8), nullable=True)
    estimate_suspect: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    revised_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revision_count: Mapped[int] = mapped_column(default=0)
    previous_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    previous_gap_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    parts: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    loss_uncertainty_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    rounding_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    level_start_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    level_end_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    level_uncertainty_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    joined_windows: Mapped[int] = mapped_column(default=0)
    full_assumed_event_ids: Mapped[list] = mapped_column(JSON, default=list)


class EnergyEventResult(Base):
    __tablename__ = "energy_event_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    energy_event_id: Mapped[int] = mapped_column(ForeignKey("energy_events.id"), unique=True)
    window_id: Mapped[int | None] = mapped_column(ForeignKey("energy_windows.id"), nullable=True)
    quantity_used: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(8))
    held: Mapped[bool] = mapped_column(Boolean, default=False)
    held_reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("energy_events.id"), nullable=True)
    capacity_checked: Mapped[bool] = mapped_column(Boolean, default=False)
    capacity_effective_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    far_multiple: Mapped[float | None] = mapped_column(Float, nullable=True)
    far_reference_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    far_earlier_fills: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reviewed: Mapped[str | None] = mapped_column(String(12), nullable=True)
    distance_since_previous_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    distance_uncertainty_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    no_distance: Mapped[bool] = mapped_column(Boolean, default=False)
    odometer_state: Mapped[str | None] = mapped_column(String(12), nullable=True)
    odometer_used_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    odometer_before_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    odometer_after_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    time_note: Mapped[bool] = mapped_column(Boolean, default=False)
    time_state: Mapped[str | None] = mapped_column(String(12), nullable=True)
    time_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    time_trip_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    time_trip_ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    time_trip_source: Mapped[str | None] = mapped_column(String(32), nullable=True)


class EnergyEventReview(Base):
    __tablename__ = "energy_event_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    energy_event_id: Mapped[int] = mapped_column(ForeignKey("energy_events.id"), unique=True)
    status: Mapped[str] = mapped_column(String(12))
    corrected_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime)


class EnergyEventFullReview(Base):
    __tablename__ = "energy_event_full_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    energy_event_id: Mapped[int] = mapped_column(ForeignKey("energy_events.id"), unique=True)
    is_full: Mapped[bool] = mapped_column(Boolean)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime)


class EnergyEventFieldReview(Base):
    __tablename__ = "energy_event_field_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    energy_event_id: Mapped[int] = mapped_column(ForeignKey("energy_events.id"), unique=True)
    unit: Mapped[str | None] = mapped_column(String(8), nullable=True)
    measure_point: Mapped[str | None] = mapped_column(String(8), nullable=True)
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    charge_level_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    fields: Mapped[list] = mapped_column(JSON)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime)


class EnergyEventOdometerReview(Base):
    __tablename__ = "energy_event_odometer_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    energy_event_id: Mapped[int] = mapped_column(ForeignKey("energy_events.id"), unique=True)
    status: Mapped[str] = mapped_column(String(12))
    corrected_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime)


class EnergyEventTimeReview(Base):
    __tablename__ = "energy_event_time_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    energy_event_id: Mapped[int] = mapped_column(ForeignKey("energy_events.id"), unique=True)
    status: Mapped[str] = mapped_column(String(12))
    corrected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime)


class OdometerReadingReview(Base):
    __tablename__ = "odometer_reading_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    odometer_reading_id: Mapped[int] = mapped_column(ForeignKey("odometer_readings.id"), unique=True)
    status: Mapped[str] = mapped_column(String(12))
    corrected_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime)


class OdometerReadingResult(Base):
    __tablename__ = "odometer_reading_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    odometer_reading_id: Mapped[int] = mapped_column(ForeignKey("odometer_readings.id"), unique=True)
    state: Mapped[str] = mapped_column(String(12))
    reading_km: Mapped[float] = mapped_column(Float)
    used_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    previous_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    next_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    previous_recorded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_recorded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    previous_gps_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    next_gps_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    first_error_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    second_error_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    hold_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    level_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime)


class OdometerStepReset(Base):
    __tablename__ = "odometer_step_resets"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    odometer_reading_id: Mapped[int] = mapped_column(ForeignKey("odometer_readings.id"), unique=True)
    effective_at: Mapped[datetime] = mapped_column(DateTime)
    note: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(DateTime)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class OdometerStepResult(Base):
    __tablename__ = "odometer_step_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    odometer_reading_id: Mapped[int] = mapped_column(ForeignKey("odometer_readings.id"), unique=True)
    from_km: Mapped[float] = mapped_column(Float)
    to_km: Mapped[float] = mapped_column(Float)
    recorded_at: Mapped[datetime] = mapped_column(DateTime)
    previous_recorded_at: Mapped[datetime] = mapped_column(DateTime)
    continues: Mapped[bool] = mapped_column(Boolean)
    readings_since: Mapped[int] = mapped_column()
    state: Mapped[str] = mapped_column(String(12))


class BaselineCheck(Base):
    __tablename__ = "baseline_checks"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), unique=True)
    state: Mapped[str] = mapped_column(String(12))
    own_efficiency: Mapped[float | None] = mapped_column(Float, nullable=True)
    model_efficiency: Mapped[float | None] = mapped_column(Float, nullable=True)
    efficiency_unit: Mapped[str] = mapped_column(String(16))
    worse_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    windows_used: Mapped[int] = mapped_column(default=0)
    measure_point: Mapped[str | None] = mapped_column(String(12), nullable=True)
    computed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    confirmed_efficiency: Mapped[float | None] = mapped_column(Float, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class BaselineConfirmation(Base):
    __tablename__ = "baseline_confirmations"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), unique=True)
    own_efficiency: Mapped[float] = mapped_column(Float)
    efficiency_unit: Mapped[str] = mapped_column(String(16))
    confirmed_at: Mapped[datetime] = mapped_column(DateTime)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)


class EnergyNotice(Base):
    __tablename__ = "energy_notices"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    window_ids: Mapped[list] = mapped_column(JSON, default=list)
    as_of_day: Mapped[date] = mapped_column(Date)
    unit: Mapped[str] = mapped_column(String(8))
    net_gap_qty: Mapped[float] = mapped_column(Float)
    code: Mapped[str] = mapped_column(String(32))


class ReferenceProposal(Base):
    __tablename__ = "reference_proposals"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), unique=True)
    state: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    energy_unit: Mapped[str] = mapped_column(String(8))
    efficiency_unit: Mapped[str] = mapped_column(String(16))
    measure_point: Mapped[str | None] = mapped_column(String(12), nullable=True)
    proposed_efficiency: Mapped[float] = mapped_column(Float)
    model_efficiency: Mapped[float] = mapped_column(Float)
    headroom_qty: Mapped[float] = mapped_column(Float)
    median_gap_pct: Mapped[float] = mapped_column(Float)
    window_ids: Mapped[list] = mapped_column(JSON, default=list)
    windows_used: Mapped[int] = mapped_column(default=0)
    computed_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class OwnReference(Base):
    __tablename__ = "own_references"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), unique=True)
    efficiency: Mapped[float] = mapped_column(Float)
    efficiency_unit: Mapped[str] = mapped_column(String(16))
    measure_point: Mapped[str | None] = mapped_column(String(12), nullable=True)
    model_efficiency_at_set: Mapped[float] = mapped_column(Float)
    headroom_qty: Mapped[float] = mapped_column(Float)
    window_ids: Mapped[list] = mapped_column(JSON, default=list)
    set_at: Mapped[datetime] = mapped_column(DateTime)
    note: Mapped[str] = mapped_column(String(500))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lapsed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lapse_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)


class OwnerSetting(Base):
    __tablename__ = "owner_settings"
    __table_args__ = (UniqueConstraint("owner_id", "key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    key: Mapped[str] = mapped_column(String(48))
    value: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class Flag(Base):
    __tablename__ = "flags"
    __table_args__ = (Index("ix_flag_vehicle_kind_first", "vehicle_id", "kind", "first_as_of"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(12))
    first_as_of: Mapped[date] = mapped_column(Date)
    last_as_of: Mapped[date] = mapped_column(Date)
    window_start: Mapped[date] = mapped_column(Date)
    window_end: Mapped[date] = mapped_column(Date)
    unexplained_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    unexplained_energy: Mapped[float | None] = mapped_column(Float, nullable=True)
    energy_unit: Mapped[str | None] = mapped_column(String(8), nullable=True)
    evidence_days: Mapped[list] = mapped_column(JSON, default=list)
    evidence_windows: Mapped[list] = mapped_column(JSON, default=list)
    evidence_events: Mapped[list] = mapped_column(JSON, default=list)
    code: Mapped[str] = mapped_column(String(32))
    facts: Mapped[dict] = mapped_column(JSON, default=dict)
    explanation: Mapped[str] = mapped_column(Text)
    suppressed_by_notice: Mapped[bool] = mapped_column(Boolean, default=False)
    held_state: Mapped[str | None] = mapped_column(String(12), nullable=True)
    raised_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    withdrawn_reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    withdrawn_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    superseded_by_id: Mapped[int | None] = mapped_column(nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    checked_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    checked_through: Mapped[date | None] = mapped_column(Date, nullable=True)
    checked_unexplained_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    checked_unexplained_energy: Mapped[float | None] = mapped_column(Float, nullable=True)
    since_check_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    since_check_unit: Mapped[str | None] = mapped_column(String(8), nullable=True)
    follows_flag_id: Mapped[int | None] = mapped_column(nullable=True)
    tier: Mapped[str] = mapped_column(String(8), default="flag")
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    promotion_reason: Mapped[str | None] = mapped_column(String(12), nullable=True)
    estimated_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    value_basis: Mapped[str | None] = mapped_column(String(20), nullable=True)


class FlagHistory(Base):
    __tablename__ = "flag_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    flag_id: Mapped[int] = mapped_column(ForeignKey("flags.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime)
    event: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class EnergyPrice(Base):
    __tablename__ = "energy_prices"
    __table_args__ = (UniqueConstraint("owner_id", "energy_type", "effective_from"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    energy_type: Mapped[str] = mapped_column(String(8))
    unit: Mapped[str] = mapped_column(String(8))
    price_per_unit: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(8))
    effective_from: Mapped[date] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class FleetNotice(Base):
    __tablename__ = "fleet_notices"
    __table_args__ = (UniqueConstraint("owner_id", "day", "problem", "cars_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    day: Mapped[date] = mapped_column(Date)
    problem: Mapped[str] = mapped_column(String(24))
    kind: Mapped[str] = mapped_column(String(8))
    vehicle_ids: Mapped[list] = mapped_column(JSON, default=list)
    cars_key: Mapped[str] = mapped_column(String(120))
    cars_affected: Mapped[int] = mapped_column()
    cars_assessed: Mapped[int] = mapped_column()
    run_start: Mapped[date] = mapped_column(Date)
    run_days: Mapped[int] = mapped_column()
    standing: Mapped[bool] = mapped_column(Boolean, default=False)
    code: Mapped[str] = mapped_column(String(32))
    message: Mapped[str] = mapped_column(Text)
    car_checks: Mapped[list] = mapped_column(JSON, default=list)


class SteadyRatioConfirmation(Base):
    __tablename__ = "steady_ratio_confirmations"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), unique=True)
    ratio: Mapped[float] = mapped_column(Float)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lapsed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lapse_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)


class SteadyRatio(Base):
    __tablename__ = "steady_ratios"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), unique=True)
    status: Mapped[str] = mapped_column(String(16))
    proposed_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    days_used: Mapped[int] = mapped_column(default=0)
    stable_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    computed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    confirmed_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_state: Mapped[str] = mapped_column(String(12), default="none")
    ignored_km_week: Mapped[float | None] = mapped_column(Float, nullable=True)
    proposed_ignored_km_week: Mapped[float | None] = mapped_column(Float, nullable=True)
    applying: Mapped[bool] = mapped_column(Boolean, default=False)
    lapses_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class StandbyNote(Base):
    __tablename__ = "standby_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    first_day: Mapped[date] = mapped_column(Date)
    last_day: Mapped[date] = mapped_column(Date)
    event_count: Mapped[int] = mapped_column()
    quantity: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(8))


class PeerComparison(Base):
    __tablename__ = "peer_comparisons"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), unique=True)
    computed_on: Mapped[date] = mapped_column(Date)
    window_start: Mapped[date] = mapped_column(Date)
    window_end: Mapped[date] = mapped_column(Date)
    days: Mapped[int] = mapped_column()
    unexplained_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    paid_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    peer_count: Mapped[int] = mapped_column(default=0)
    peer_median_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    floor_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    multiple: Mapped[float | None] = mapped_column(Float, nullable=True)
    state: Mapped[str] = mapped_column(String(16))


class TripReview(Base):
    __tablename__ = "trip_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    gps_trip_id: Mapped[int] = mapped_column(ForeignKey("gps_trips.id"), unique=True)
    status: Mapped[str] = mapped_column(String(12))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime)


class TripFigureReview(Base):
    __tablename__ = "trip_figure_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    gps_trip_id: Mapped[int] = mapped_column(ForeignKey("gps_trips.id"), unique=True)
    status: Mapped[str] = mapped_column(String(12))
    corrected_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime)


class RowConflict(Base):
    __tablename__ = "row_conflicts"
    __table_args__ = (UniqueConstraint("owner_id", "kind", "subject_id", "uploaded_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    kind: Mapped[str] = mapped_column(String(8))
    subject_id: Mapped[int] = mapped_column()
    upload_id: Mapped[int | None] = mapped_column(ForeignKey("uploads.id"), nullable=True)
    row_number: Mapped[int] = mapped_column()
    stored: Mapped[dict] = mapped_column(JSON)
    uploaded: Mapped[dict] = mapped_column(JSON)
    unit: Mapped[str | None] = mapped_column(String(8), nullable=True)
    uploaded_key: Mapped[str] = mapped_column(String(64))
    actionable: Mapped[bool] = mapped_column(Boolean, default=True)
    state: Mapped[str] = mapped_column(String(12), default="open")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decision_id: Mapped[int | None] = mapped_column(nullable=True)
    batch_id: Mapped[int | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class OdometerSilence(Base):
    __tablename__ = "odometer_silences"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), unique=True)
    last_reading_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    first_activity_on: Mapped[date] = mapped_column(Date)
    latest_activity_on: Mapped[date] = mapped_column(Date)
    trips: Mapped[int] = mapped_column(default=0)
    gps_km: Mapped[float] = mapped_column(Float, default=0.0)
    fills: Mapped[list] = mapped_column(JSON)
    built_at: Mapped[datetime] = mapped_column(DateTime)


class TripOverlap(Base):
    __tablename__ = "trip_overlaps"
    __table_args__ = (UniqueConstraint("vehicle_id", "source", "started_at", "ended_at", "device_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    source: Mapped[str] = mapped_column(String(32))
    upload_id: Mapped[int | None] = mapped_column(ForeignKey("uploads.id"), nullable=True)
    row_number: Mapped[int] = mapped_column()
    started_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime] = mapped_column(DateTime)
    distance_km: Mapped[float] = mapped_column(Float)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    kept_trip_id: Mapped[int] = mapped_column(ForeignKey("gps_trips.id"))
    kept_device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    overlap_share: Mapped[float] = mapped_column(Float)
    recorded_at: Mapped[datetime] = mapped_column(DateTime)


class DeviceOverlapNote(Base):
    __tablename__ = "device_overlap_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    source: Mapped[str] = mapped_column(String(32))
    device_a_id: Mapped[int] = mapped_column(ForeignKey("devices.id"))
    device_b_id: Mapped[int] = mapped_column(ForeignKey("devices.id"))
    trips: Mapped[int] = mapped_column()
    km_once: Mapped[float] = mapped_column(Float)
    km_twice: Mapped[float] = mapped_column(Float)
    first_day: Mapped[date] = mapped_column(Date)
    last_day: Mapped[date] = mapped_column(Date)
    primary_device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    skipped_fast: Mapped[int] = mapped_column(default=0)
    built_at: Mapped[datetime] = mapped_column(DateTime)


class TripPrimaryDevice(Base):
    __tablename__ = "trip_primary_devices"
    __table_args__ = (UniqueConstraint("vehicle_id", "source"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    source: Mapped[str] = mapped_column(String(32))
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"))
    note: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(DateTime)


class HoldMark(Base):
    __tablename__ = "hold_marks"
    __table_args__ = (UniqueConstraint("owner_id", "kind", "subject_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    subject_id: Mapped[int] = mapped_column()
    first_seen_on: Mapped[date] = mapped_column(Date)


class DecisionLog(Base):
    __tablename__ = "decision_log"
    __table_args__ = (Index("ix_decision_item", "owner_id", "item_kind", "item_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(32))
    item_kind: Mapped[str] = mapped_column(String(16))
    item_id: Mapped[int | None] = mapped_column(nullable=True)
    item_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    choice: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    effect: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    leaves_evidence_out: Mapped[bool] = mapped_column(Boolean, default=False)
    reverses_id: Mapped[int | None] = mapped_column(nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime)


class TripResult(Base):
    __tablename__ = "trip_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    gps_trip_id: Mapped[int] = mapped_column(ForeignKey("gps_trips.id"), unique=True)
    state: Mapped[str] = mapped_column(String(12))
    distance_km: Mapped[float] = mapped_column(Float)
    speed_kmh: Mapped[float | None] = mapped_column(Float, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime] = mapped_column(DateTime)
    source: Mapped[str] = mapped_column(String(32))
    day_figures: Mapped[list | None] = mapped_column(JSON, nullable=True)
    held_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    held_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    held_days: Mapped[int | None] = mapped_column(nullable=True)
