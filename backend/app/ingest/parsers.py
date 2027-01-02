import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime

from app.models import (
    ENERGY_TYPES,
    UNIT_FOR_ENERGY_TYPE,
)
from app.timeutil import to_ist

REQUIRED_COLUMNS = {
    "vehicles": ("registration", "model", "energy_type", "baseline_efficiency", "efficiency_unit"),
    "odometer": ("registration", "recorded_at", "reading_km"),
    "trips": ("registration", "started_at", "ended_at", "distance_km", "source"),
    "energy": ("registration", "occurred_at", "event_type", "quantity", "unit"),
    "device_seen": ("registration", "device_serial", "seen_on"),
    "vehicle_events": ("registration", "kind", "effective_at"),
}

DATE_SHAPE = re.compile(r"\d{4}-\d{2}-\d{2}")
TIME_SHAPE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?"
)

TIME_ACCEPTED = (
    "YYYY-MM-DDTHH:MM or YYYY-MM-DDTHH:MM:SS (a space may replace T; an optional Z or "
    "+HH:MM offset; no offset means IST)"
)
DATE_ACCEPTED = "YYYY-MM-DD"

DATE_COLUMNS = {
    "vehicles": (),
    "odometer": (("recorded_at", "time"),),
    "trips": (("started_at", "time"), ("ended_at", "time")),
    "energy": (("occurred_at", "time"), ("started_at", "time", "optional")),
    "device_seen": (("seen_on", "date"),),
    "vehicle_events": (("effective_at", "time"),),
}

NUMBER_SHAPE = re.compile(r"-?[0-9]+(\.[0-9]+)?")
NUMBER_ACCEPTED = (
    "digits with an optional dot and decimals, for example 150000 or 40.5: no commas, "
    "no spaces, no letters, no exponent"
)

CAPACITY_UNIT_FOR_EFFICIENCY = {"km/l": "litre", "km/kg": "kg", "km/kWh": "kWh"}

NUMBER_COLUMNS = {
    "vehicles": (
        ("baseline_efficiency", "efficiency_unit"),
        ("odometer_max_km", "km"),
        ("capacity", "capacity"),
    ),
    "odometer": (("reading_km", "km"),),
    "trips": (("distance_km", "km"),),
    "energy": (
        ("quantity", "unit"),
        ("amount", None),
        ("odometer_km", "km"),
        ("charge_level", "percent"),
    ),
    "device_seen": (),
    "vehicle_events": (("new_baseline_efficiency", "new_efficiency_unit"),),
}

EVENT_KINDS = ("odometer_reset", "tracker_swap", "ownership_change", "energy_type_change")

EFFICIENCY_UNITS_FOR_TYPE = {
    "petrol": ("km/l",),
    "diesel": ("km/l",),
    "cng": ("km/kg",),
    "ev": ("km/kWh",),
    "hybrid": ("km/l", "km/kg"),
}


@dataclass
class Rejection:
    reason: str
    code: str | None = None
    says: str | None = None
    reason_code: str = "other"

    def __post_init__(self):
        if self.reason_code == "other" and self.code is not None:
            self.reason_code = self.code


@dataclass
class ParseContext:
    vehicles: dict = field(default_factory=dict)
    sources: set = field(default_factory=set)
    type_changes: dict = field(default_factory=dict)
    date_sources: set = field(default_factory=set)


def _text(row, key):
    value = row.get(key)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _number(row, key):
    raw = _text(row, key)
    if raw is None:
        return None, f"{key} is missing"
    try:
        value = float(raw)
    except ValueError:
        return None, f"{key} is not a number"
    if not math.isfinite(value):
        return None, f"{key} is not a number"
    return value, None


def _time(row, key):
    raw = _text(row, key)
    if raw is None:
        return None, f"{key} is missing"
    if not TIME_SHAPE.fullmatch(raw):
        return None, f"{key} is not in the accepted format"
    try:
        return to_ist(datetime.fromisoformat(raw)), None
    except ValueError:
        return None, f"{key} is not an ISO 8601 time"


def _day_start(row, key):
    raw = _text(row, key)
    if raw is None:
        return None, f"{key} is missing"
    if TIME_SHAPE.fullmatch(raw):
        return None, "this source is recorded as date only; the row has a time"
    if not DATE_SHAPE.fullmatch(raw):
        return None, f"{key} is not in the accepted format"
    try:
        return datetime.combine(date.fromisoformat(raw), datetime.min.time()), None
    except ValueError:
        return None, f"{key} is not an ISO 8601 date"


def _flag(raw):
    if raw is None:
        return True, None
    lowered = raw.lower()
    if lowered in ("true", "1", "yes", "y"):
        return True, None
    if lowered in ("false", "0", "no", "n"):
        return False, None
    return None, "is_full must be true or false"


def parse_row(kind: str, row: dict, context: ParseContext):
    handler = PARSERS[kind]
    return handler(row, context)


def _vehicle_row(row, context):
    registration = _text(row, "registration")
    if registration is None:
        return Rejection("registration is missing", reason_code="bad_value")
    model = _text(row, "model")
    if model is None:
        return Rejection("model is missing", reason_code="bad_value")
    energy_type = (_text(row, "energy_type") or "").lower()
    if energy_type not in ENERGY_TYPES:
        return Rejection(f"energy_type must be one of {', '.join(ENERGY_TYPES)}")
    baseline, error = _number(row, "baseline_efficiency")
    if error:
        return Rejection(error, reason_code="bad_value")
    if baseline <= 0:
        return Rejection("baseline_efficiency must be above 0", reason_code="bad_value")
    unit = _text(row, "efficiency_unit")
    allowed = EFFICIENCY_UNITS_FOR_TYPE[energy_type]
    if unit not in allowed:
        return Rejection(
            f"efficiency unit {unit} does not fit energy type {energy_type}; use {' or '.join(allowed)}"
        )
    capacity = None
    if _text(row, "odometer_max_km") is not None:
        capacity, error = _number(row, "odometer_max_km")
        if error:
            return Rejection(error, reason_code="bad_value")
        if capacity <= 0:
            return Rejection("odometer_max_km must be above 0", reason_code="bad_value")
    tank = None
    if _text(row, "capacity") is not None:
        tank, error = _number(row, "capacity")
        if error:
            return Rejection(error, reason_code="bad_value")
        if tank <= 0:
            return Rejection("capacity must be above 0", reason_code="bad_value")
        if energy_type == "hybrid":
            return Rejection("capacity is not accepted for a hybrid car", reason_code="bad_value")
    return {
        "registration": registration,
        "model": model,
        "energy_type": energy_type,
        "baseline_efficiency": baseline,
        "efficiency_unit": unit,
        "odometer_max_km": capacity,
        "capacity_qty": tank,
    }


def _vehicle_rejection(error):
    code = "unknown_registration" if error.startswith("unknown registration") else "other"
    return Rejection(error, reason_code=code)


def _vehicle_for(row, context):
    registration = _text(row, "registration")
    if registration is None:
        return None, "registration is missing"
    vehicle = context.vehicles.get(registration)
    if vehicle is None:
        return None, f"unknown registration {registration}"
    return vehicle, None


def _odometer_row(row, context):
    vehicle, error = _vehicle_for(row, context)
    if error:
        return _vehicle_rejection(error)
    recorded_at, error = _time(row, "recorded_at")
    if error:
        return Rejection(error, reason_code="bad_value")
    reading, error = _number(row, "reading_km")
    if error:
        return Rejection(error, reason_code="bad_value")
    if reading < 0:
        return Rejection("reading_km must be at least 0", reason_code="bad_value")
    return {
        "vehicle": vehicle,
        "recorded_at": recorded_at,
        "reading_km": reading,
        "source": _text(row, "source") or "manual",
        "device_serial": _text(row, "device_serial"),
    }


def _trip_row(row, context):
    vehicle, error = _vehicle_for(row, context)
    if error:
        return _vehicle_rejection(error)
    started_at, error = _time(row, "started_at")
    if error:
        return Rejection(error, reason_code="bad_value")
    ended_at, error = _time(row, "ended_at")
    if error:
        return Rejection(error, reason_code="bad_value")
    if ended_at <= started_at:
        return Rejection("ended_at before started_at", reason_code="bad_value")
    distance, error = _number(row, "distance_km")
    if error:
        return Rejection(error, reason_code="bad_value")
    if distance < 0:
        return Rejection("distance_km must be at least 0", reason_code="bad_value")
    source = _text(row, "source")
    if source is None:
        return Rejection("source is missing", reason_code="bad_value")
    if source not in context.sources:
        return Rejection(f"unknown source {source}", reason_code="unknown_source")
    return {
        "vehicle": vehicle,
        "started_at": started_at,
        "ended_at": ended_at,
        "distance_km": distance,
        "source": source,
        "device_serial": _text(row, "device_serial"),
    }


def _era_type(vehicle, context, occurred_at):
    found = vehicle.energy_type
    for effective_at, new_type in context.type_changes.get(vehicle.id, ()):
        if effective_at <= occurred_at:
            found = new_type
    return found


STATUS_COUNTED = "completed"
STATUS_NOT_COUNTED = ("cancelled", "declined", "failed", "refunded")
STATUS_MESSAGE = (
    "status must be one of completed, cancelled, declined, failed, refunded; "
    "a pending row should be sent when it is final"
)


def _energy_row(row, context):
    vehicle, error = _vehicle_for(row, context)
    if error:
        return _vehicle_rejection(error)
    source = _text(row, "source") or "manual"
    time_stated = source not in context.date_sources
    if time_stated:
        occurred_at, error = _time(row, "occurred_at")
    else:
        occurred_at, error = _day_start(row, "occurred_at")
        if error is None and _text(row, "started_at") is not None:
            error = "started_at is not accepted for a source recorded as date only"
    if error:
        return Rejection(error, reason_code="bad_value")
    event_type = (_text(row, "event_type") or "").lower()
    if event_type not in ("refuel", "charge"):
        return Rejection("event_type must be refuel or charge", reason_code="bad_value")
    energy_type = (_text(row, "energy_type") or "").lower() or None
    type_stated = energy_type is not None
    era_type = _era_type(vehicle, context, occurred_at)
    unit_text = _text(row, "unit")
    if energy_type is None:
        if vehicle.energy_type == "hybrid":
            return Rejection("energy_type is required for a hybrid vehicle")
        energy_type = era_type
    if energy_type not in UNIT_FOR_ENERGY_TYPE:
        return Rejection(f"energy_type {energy_type} is not valid for an energy event")
    says = f"{energy_type} in {unit_text}" if unit_text else energy_type
    if vehicle.energy_type == "hybrid":
        if energy_type not in ("petrol", "cng"):
            return Rejection(
                f"energy type {energy_type} does not fit a hybrid vehicle", "type_mismatch", says
            )
    elif energy_type != era_type:
        if era_type != vehicle.energy_type:
            return Rejection(
                f"energy type {energy_type} does not fit vehicle energy type {era_type} "
                "after the energy_type_change event",
                "type_mismatch",
                says,
            )
        return Rejection(
            f"energy type {energy_type} does not fit vehicle energy type {era_type}; "
            "if the car was converted, record an energy type change",
            "type_mismatch",
            says,
        )
    status = None
    if "status" in row:
        status = (_text(row, "status") or "").lower()
        if status != STATUS_COUNTED and status not in STATUS_NOT_COUNTED:
            return Rejection(STATUS_MESSAGE)
    quantity, error = _number(row, "quantity")
    if error:
        return Rejection(error, reason_code="bad_value")
    if status in STATUS_NOT_COUNTED:
        if quantity < 0:
            return Rejection("quantity must be 0 or more", reason_code="bad_value")
    elif quantity <= 0:
        return Rejection(
            "quantity must be above 0; send a cancelled or refunded transaction as a row "
            "with a status, not as a negative figure"
        )
    unit = _text(row, "unit")
    expected_unit = UNIT_FOR_ENERGY_TYPE[energy_type]
    if unit != expected_unit:
        return Rejection(
            f"unit {unit} does not fit energy type {energy_type}; use {expected_unit}",
            "unit_mismatch",
            says,
        )
    is_full, error = _flag(_text(row, "is_full"))
    if error:
        return Rejection(error, reason_code="bad_value")
    is_full_stated = None if _text(row, "is_full") is None else is_full
    measure_point = (_text(row, "measure_point") or "").lower() or None
    if measure_point is not None:
        if energy_type != "ev":
            return Rejection("measure_point applies to ev only")
        if measure_point not in ("wall", "battery"):
            return Rejection("measure_point must be wall or battery", reason_code="bad_value")
    amount = None
    if _text(row, "amount") is not None:
        amount, error = _number(row, "amount")
        if error:
            return Rejection(error, reason_code="bad_value")
    odometer_km = None
    if _text(row, "odometer_km") is not None:
        odometer_km, error = _number(row, "odometer_km")
        if error:
            return Rejection(error, reason_code="bad_value")
        if odometer_km < 0:
            return Rejection("odometer_km must be at least 0", reason_code="bad_value")
    session_started_at = None
    if _text(row, "started_at") is not None:
        session_started_at, error = _time(row, "started_at")
        if error:
            return Rejection(error, reason_code="bad_value")
        if session_started_at > occurred_at:
            return Rejection("started_at is after occurred_at", reason_code="bad_value")
    charge_level_pct = None
    if _text(row, "charge_level") is not None:
        if energy_type != "ev":
            return Rejection("charge_level applies to ev only")
        charge_level_pct, error = _number(row, "charge_level")
        if error:
            return Rejection(error, reason_code="bad_value")
        if charge_level_pct < 0 or charge_level_pct > 100:
            return Rejection("charge_level must be from 0 to 100", reason_code="bad_value")
    return {
        "vehicle": vehicle,
        "occurred_at": occurred_at,
        "event_type": event_type,
        "energy_type": energy_type,
        "type_stated": type_stated,
        "quantity": quantity,
        "unit": unit,
        "is_full": is_full,
        "is_full_stated": is_full_stated,
        "measure_point": measure_point,
        "amount": amount,
        "odometer_km": odometer_km,
        "charge_level_pct": charge_level_pct,
        "session_started_at": session_started_at,
        "status": status,
        "source": source,
        "time_stated": time_stated,
        "device_serial": _text(row, "device_serial"),
    }


def _device_seen_row(row, context):
    vehicle, error = _vehicle_for(row, context)
    if error:
        return _vehicle_rejection(error)
    serial = _text(row, "device_serial")
    if serial is None:
        return Rejection("device_serial is missing", reason_code="bad_value")
    raw = _text(row, "seen_on")
    if raw is None:
        return Rejection("seen_on is missing", reason_code="bad_value")
    if not DATE_SHAPE.fullmatch(raw):
        return Rejection("seen_on is not in the accepted format", reason_code="bad_value")
    try:
        seen_on = date.fromisoformat(raw)
    except ValueError:
        return Rejection("seen_on is not an ISO 8601 date", reason_code="bad_value")
    return {"vehicle": vehicle, "device_serial": serial, "seen_on": seen_on}


def _vehicle_event_row(row, context):
    vehicle, error = _vehicle_for(row, context)
    if error:
        return _vehicle_rejection(error)
    kind = (_text(row, "kind") or "").lower()
    if kind not in EVENT_KINDS:
        return Rejection(f"kind must be one of {', '.join(EVENT_KINDS)}")
    effective_at, error = _time(row, "effective_at")
    if error:
        return Rejection(error, reason_code="bad_value")
    serial = _text(row, "device_serial")
    if kind == "tracker_swap" and serial is None:
        return Rejection("device_serial is required for tracker_swap")
    new_type = new_baseline = new_unit = None
    if kind == "energy_type_change":
        if vehicle.energy_type == "hybrid":
            return Rejection("energy_type_change does not apply to a hybrid vehicle")
        new_type = (_text(row, "new_energy_type") or "").lower()
        if new_type not in UNIT_FOR_ENERGY_TYPE:
            return Rejection("new_energy_type must be one of petrol, diesel, cng, ev", reason_code="bad_value")
        new_baseline, error = _number(row, "new_baseline_efficiency")
        if error:
            return Rejection(error, reason_code="bad_value")
        if new_baseline <= 0:
            return Rejection("new_baseline_efficiency must be above 0", reason_code="bad_value")
        new_unit = _text(row, "new_efficiency_unit")
        if new_unit not in EFFICIENCY_UNITS_FOR_TYPE[new_type]:
            allowed = " or ".join(EFFICIENCY_UNITS_FOR_TYPE[new_type])
            return Rejection(
                f"new_efficiency_unit {new_unit} does not fit energy type {new_type}; use {allowed}"
            )
    return {
        "vehicle": vehicle,
        "kind": kind,
        "effective_at": effective_at,
        "device_serial": serial,
        "note": _text(row, "note") or "",
        "new_energy_type": new_type,
        "new_baseline_efficiency": new_baseline,
        "new_efficiency_unit": new_unit,
    }


PARSERS = {
    "vehicles": _vehicle_row,
    "odometer": _odometer_row,
    "trips": _trip_row,
    "energy": _energy_row,
    "device_seen": _device_seen_row,
    "vehicle_events": _vehicle_event_row,
}
