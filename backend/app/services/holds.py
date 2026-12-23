from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.duplicates import LEFT_OUT
from app.models import (
    DailyReconciliation,
    EnergyEventResult,
    HoldMark,
    OdometerReadingResult,
    ReconciliationInterval,
    RegistrationMatch,
    TripResult,
)

AGEING_KINDS = ("trip", "reading", "fill", "registration")

STANDING = (
    ("trip", TripResult, TripResult.gps_trip_id, (TripResult.state == "undecided",)),
    (
        "reading",
        OdometerReadingResult,
        OdometerReadingResult.odometer_reading_id,
        (OdometerReadingResult.state == "held",),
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


def add_waiting(session: Session, owner_id: int, checks: dict, as_of: date) -> None:
    seen = _first_seen(session, owner_id)
    for key, kind, subject, keeps in (
        ("implausible_trips", "trip", "trip_id", lambda r: _trip_keeps(session, owner_id, r)),
        ("odometer_readings_held", "reading", "reading_id", _reading_keeps),
        ("fills_held", "fill", "event_id", lambda r: {"quantity": r["quantity"], "unit": r["unit"]}),
        ("fill_inside_trip", "fill_time", "event_id", lambda r: None),
        ("event_odometer", "fill_odometer", "event_id", lambda r: None),
    ):
        for row in checks[key]:
            row["waiting_days"] = waiting_days(as_of, seen.get((kind, row[subject])))
            row["keeps"] = keeps(row)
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
    ("fill", "fills_held", "vehicle_id", "fill", "fills"),
    ("registration_match", "registration_matches_held", "candidate_vehicle_id", "registration match", "registration matches"),
)


def _days_text(days: int) -> str:
    return f"{days} day" if days == 1 else f"{days} days"


def not_fully_checked_text(items: list) -> str:
    names = {kind: (one, many) for kind, _, _, one, many in ITEM_ORDER}
    parts = []
    for item in items:
        one, many = names[item["kind"]]
        noun = one if item["count"] == 1 else many
        parts.append(f"{item['count']} {noun} held for {_days_text(item['oldest_waiting_days'])}")
    return "not fully checked: " + "; ".join(parts)


def not_fully_checked(checks: dict, vehicles: list, age_days: int) -> dict:
    registrations = {v.id: v.registration for v in vehicles}
    oldest = {}
    grouped = {}
    for kind, key, column, _, _ in ITEM_ORDER:
        for row in checks[key]:
            days = row["waiting_days"]
            if days is not None and days > age_days:
                vehicle_id = row[column]
                oldest[vehicle_id] = max(days, oldest.get(vehicle_id, 0))
                entry = grouped.setdefault(vehicle_id, {}).setdefault(
                    kind, {"kind": kind, "count": 0, "oldest_waiting_days": 0}
                )
                entry["count"] += 1
                entry["oldest_waiting_days"] = max(entry["oldest_waiting_days"], days)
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
