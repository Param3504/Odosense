from datetime import date

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.engine.duplicates import LEFT_OUT
from app.models import (
    DailyReconciliation,
    EnergyEventResult,
    HoldMark,
    OdometerReadingResult,
    OdometerStepResult,
    ReconciliationInterval,
    RegistrationMatch,
    RowConflict,
    TripResult,
    UnknownPlate,
    Upload,
)

AGEING_KINDS = ("trip", "reading", "fill", "registration", "conflict")

STANDING = (
    ("trip", TripResult, TripResult.gps_trip_id, (TripResult.state == "undecided",)),
    (
        "reading",
        OdometerReadingResult,
        OdometerReadingResult.odometer_reading_id,
        (OdometerReadingResult.state == "held",),
    ),
    (
        "odometer_step",
        OdometerStepResult,
        OdometerStepResult.odometer_reading_id,
        (OdometerStepResult.continues.is_(True), OdometerStepResult.state == "open"),
    ),
    (
        "fill",
        EnergyEventResult,
        EnergyEventResult.energy_event_id,
        (EnergyEventResult.held.is_(True), EnergyEventResult.held_reason != LEFT_OUT),
    ),
    (
        "fill_time",
        EnergyEventResult,
        EnergyEventResult.energy_event_id,
        (EnergyEventResult.time_note.is_(True), EnergyEventResult.time_state == "noted"),
    ),
    (
        "fill_odometer",
        EnergyEventResult,
        EnergyEventResult.energy_event_id,
        (EnergyEventResult.odometer_state == "conflict",),
    ),
    ("conflict", RowConflict, RowConflict.id, (RowConflict.state == "open",)),
    (
        "plate",
        UnknownPlate,
        UnknownPlate.id,
        (
            or_(
                UnknownPlate.state == "open",
                and_(UnknownPlate.state == "ignored", UnknownPlate.reopened.is_(True)),
            ),
        ),
    ),
)


def sync_hold_marks(session: Session, owner_id: int, today: date) -> None:
    standing = set()
    for kind, model, column, conditions in STANDING:
        for subject_id in session.scalars(select(column).where(model.owner_id == owner_id, *conditions)):
            standing.add((kind, subject_id))
    marks = {
        (m.kind, m.subject_id): m
        for m in session.scalars(select(HoldMark).where(HoldMark.owner_id == owner_id))
    }
    for key, mark in marks.items():
        if key not in standing:
            session.delete(mark)
    for kind, subject_id in sorted(standing - set(marks)):
        session.add(HoldMark(owner_id=owner_id, kind=kind, subject_id=subject_id, first_seen_on=today))
    session.flush()


def waiting_days(as_of: date, first_seen: date | None):
    return None if first_seen is None else max(0, (as_of - first_seen).days)


def _first_seen(session: Session, owner_id: int) -> dict:
    return {
        (m.kind, m.subject_id): m.first_seen_on
        for m in session.scalars(select(HoldMark).where(HoldMark.owner_id == owner_id))
    }


def _odometer_km(session: Session, owner_id: int, vehicle_id: int, first: date, last: date):
    rows = list(
        session.scalars(
            select(DailyReconciliation).where(
                DailyReconciliation.owner_id == owner_id,
                DailyReconciliation.vehicle_id == vehicle_id,
                DailyReconciliation.day >= first,
                DailyReconciliation.day <= last,
            )
        )
    )
    figures = [r.odo_km for r in rows if r.interval_id is None and r.odo_km is not None]
    interval_ids = {r.interval_id for r in rows if r.interval_id is not None}
    if interval_ids:
        figures += [
            i.odo_km
            for i in session.scalars(
                select(ReconciliationInterval).where(
                    ReconciliationInterval.owner_id == owner_id,
                    ReconciliationInterval.id.in_(interval_ids),
                )
            )
            if i.odo_km is not None
        ]
    return round(sum(figures), 2) if figures else None


def _trip_keeps(session: Session, owner_id: int, row: dict):
    if not row["held_days"]:
        return None
    first, last = date.fromisoformat(row["held_from"]), date.fromisoformat(row["held_to"])
    return {
        "days": row["held_days"],
        "odometer_km": _odometer_km(session, owner_id, row["vehicle_id"], first, last),
    }


def _reading_keeps(row: dict):
    if not row["previous_recorded_at"] or not row["next_recorded_at"]:
        return None
    before = date.fromisoformat(row["previous_recorded_at"][:10])
    after = date.fromisoformat(row["next_recorded_at"][:10])
    return {"days": (after - before).days, "judged_as_one": True}


def _rows(checks: dict, key: str) -> list:
    value = checks[key]
    return value["items"] if isinstance(value, dict) else value


def add_conflict_waiting(session: Session, owner_id: int, block: dict, as_of: date) -> None:
    seen = _first_seen(session, owner_id)
    for row in block["items"]:
        row["waiting_days"] = waiting_days(as_of, seen.get(("conflict", row["id"])))


def add_waiting(session: Session, owner_id: int, checks: dict, as_of: date) -> None:
    seen = _first_seen(session, owner_id)
    for key, kind, subject, keeps in (
        ("implausible_trips", "trip", "trip_id", lambda r: _trip_keeps(session, owner_id, r)),
        ("odometer_readings_held", "reading", "reading_id", _reading_keeps),
        ("odometer_steps", "odometer_step", "odometer_reading_id", lambda r: None),
        ("fills_held", "fill", "event_id", lambda r: {"quantity": r["quantity"], "unit": r["unit"]}),
        ("fill_inside_trip", "fill_time", "event_id", lambda r: None),
        ("event_odometer", "fill_odometer", "event_id", lambda r: None),
        ("row_conflicts", "conflict", "id", lambda r: None),
        ("unknown_plates", "plate", "id", lambda r: None),
    ):
        for row in _rows(checks, key):
            first = seen.get((kind, row[subject]))
            row["waiting_days"] = waiting_days(as_of, first)
            row["keeps"] = keeps(row)
    uploaded = {
        u.id: u.uploaded_at.date()
        for u in session.scalars(select(Upload).where(Upload.owner_id == owner_id))
    }
    for row in checks["energy_reported_cancelled"]:
        days = [uploaded[r["upload_id"]] for r in row["reports"] if r["upload_id"] in uploaded]
        row["waiting_days"] = waiting_days(as_of, min(days) if days else None)
        row["keeps"] = None
    created = {
        m.id: m.created_at.date()
        for m in session.scalars(select(RegistrationMatch).where(RegistrationMatch.owner_id == owner_id))
    }
    for row in checks["registration_matches_held"]:
        row["waiting_days"] = waiting_days(as_of, created.get(row["match_id"]))
        row["keeps"] = {"rows": row["rows_held"]}


ITEM_ORDER = (
    ("trip", "implausible_trips", "vehicle_id", "trip", "trips"),
    ("odometer_reading", "odometer_readings_held", "vehicle_id", "odometer reading", "odometer readings"),
    ("odometer_step", "odometer_steps", "vehicle_id", "odometer step", "odometer steps"),
    ("fill", "fills_held", "vehicle_id", "fill", "fills"),
    (
        "fill_reported_cancelled",
        "energy_reported_cancelled",
        "vehicle_id",
        "fill reported cancelled after it was counted",
        "fills reported cancelled after they were counted",
    ),
    ("registration_match", "registration_matches_held", "candidate_vehicle_id", "registration match", "registration matches"),
    (
        "row_conflict",
        "row_conflicts",
        "vehicle_id",
        "row differing from stored figures",
        "rows differing from stored figures",
    ),
    ("odometer_silent", "odometer_silent", "vehicle_id", "no odometer readings", "no odometer readings"),
)


def _days_text(days: int) -> str:
    return f"{days} day" if days == 1 else f"{days} days"


def not_fully_checked_text(items: list) -> str:
    names = {kind: (one, many) for kind, _, _, one, many in ITEM_ORDER}
    parts = []
    for item in items:
        one, many = names[item["kind"]]
        noun = one if item["count"] == 1 else many
        lead = f"{item['count']} {noun}"
        days = _days_text(item["oldest_waiting_days"])
        if item["kind"] == "fill_reported_cancelled":
            parts.append(f"{lead}, waiting {days}")
        elif item["kind"] == "odometer_step":
            parts.append(f"{lead} waiting for {days}")
        elif item["kind"] == "odometer_silent":
            parts.append(f"no odometer readings for {days}")
        else:
            parts.append(f"{lead} held for {days}")
    return "not fully checked: " + "; ".join(parts)


def not_fully_checked(checks: dict, vehicles: list, age_days: int) -> dict:
    registrations = {v.id: v.registration for v in vehicles}
    oldest = {}
    grouped = {}
    for kind, key, column, _, _ in ITEM_ORDER:
        if kind == "odometer_silent":
            continue
        for row in _rows(checks, key):
            days = row["waiting_days"]
            if days is not None and days > age_days:
                vehicle_id = row[column]
                oldest[vehicle_id] = max(days, oldest.get(vehicle_id, 0))
                entry = grouped.setdefault(vehicle_id, {}).setdefault(
                    kind, {"kind": kind, "count": 0, "oldest_waiting_days": 0}
                )
                entry["count"] += 1
                entry["oldest_waiting_days"] = max(entry["oldest_waiting_days"], days)
    for row in checks.get("odometer_silent", {"cars": []})["cars"]:
        vehicle_id = row["vehicle_id"]
        days = row["silent_days"]
        oldest[vehicle_id] = max(days, oldest.get(vehicle_id, 0))
        grouped.setdefault(vehicle_id, {})["odometer_silent"] = {
            "kind": "odometer_silent",
            "count": 1,
            "oldest_waiting_days": days,
        }
    order = [kind for kind, _, _, _, _ in ITEM_ORDER]
    cars = []
    for i in sorted(oldest, key=lambda i: (registrations.get(i, ""), i)):
        items = [grouped[i][k] for k in order if k in grouped[i]]
        cars.append(
            {
                "vehicle_id": i,
                "registration": registrations.get(i, ""),
                "oldest_waiting_days": oldest[i],
                "items": items,
                "text": not_fully_checked_text(items),
            }
        )
    return {"count": len(cars), "cars": cars}
