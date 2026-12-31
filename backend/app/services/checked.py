from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.figures import shown
from app.engine.flagging import growth_threshold
from app.models import DecisionLog, EnergyNotCounted, Flag, Upload



def _num(value, unit="km"):
    return shown(value, unit)


def checked_figure(flag):
    if flag.checked_unexplained_energy is not None:
        return flag.checked_unexplained_energy
    return flag.checked_unexplained_km


def figure_unit(flag):
    if flag.checked_unexplained_energy is not None:
        return flag.energy_unit
    if flag.checked_unexplained_km is not None:
        return "km"
    return None


def since_check_row(flag, settings):
    if flag.checked_at is None:
        return None
    on = flag.checked_at.date().isoformat()
    through = flag.checked_through.isoformat() if flag.checked_through else None
    figure = checked_figure(flag)
    if flag.since_check_value is None or figure is None or flag.since_check_unit is None:
        return {
            "value": None,
            "unit": None,
            "checked_on": on,
            "checked_through": through,
            "growth_threshold": None,
            "text": f"Checked on {on}. No figure to follow for this kind.",
        }
    unit = flag.since_check_unit
    threshold = growth_threshold(flag.kind, figure, settings, flag.energy_unit)
    return {
        "value": flag.since_check_value,
        "unit": unit,
        "checked_on": on,
        "checked_through": through,
        "growth_threshold": round(threshold, 2),
        "text": (
            f"Checked on {on}. Since then {_num(flag.since_check_value, unit)} {unit} more, against "
            f"{_num(threshold, unit)} {unit} that would raise a new flag."
        ),
    }


def open_checked_flags(session: Session, owner_id: int):
    return list(
        session.scalars(
            select(Flag)
            .where(
                Flag.owner_id == owner_id,
                Flag.checked_at.is_not(None),
                Flag.status == "open",
                Flag.tier == "flag",
            )
            .order_by(Flag.vehicle_id, Flag.id)
        )
    )


def building_rows(flags, registrations, settings):
    rows = []
    for flag in flags:
        figure = checked_figure(flag)
        value = flag.since_check_value
        if value is None or figure is None or value <= 0:
            continue
        if value < settings.checked_building_share * figure:
            continue
        row = {
            "vehicle_id": flag.vehicle_id,
            "registration": registrations.get(flag.vehicle_id, ""),
            "flag_id": flag.id,
            "checked_on": flag.checked_at.date().isoformat(),
            "since_check_value": value,
            "unit": flag.since_check_unit,
            "checked_figure": figure,
        }
        row["text"] = building_line(row)
        rows.append(row)
    return rows


def building_line(row):
    return (
        f"Checked, still building: {row['registration']} +{_num(row['since_check_value'], row['unit'])} "
        f"{row['unit']} since {row['checked_on']}"
    )


def checked_times(session: Session, owner_id: int, vehicle_id: int, today: date, settings):
    weeks = int(settings.checked_many_weeks)
    need = int(settings.checked_many_count)
    first = today - timedelta(days=7 * weeks - 1)
    entries = list(
        session.scalars(
            select(DecisionLog)
            .where(
                DecisionLog.owner_id == owner_id,
                DecisionLog.vehicle_id == vehicle_id,
                DecisionLog.kind == "flag_checked",
                DecisionLog.decided_at >= datetime(first.year, first.month, first.day),
                DecisionLog.decided_at < datetime(today.year, today.month, today.day) + timedelta(days=1),
            )
            .order_by(DecisionLog.id)
        )
    )
    if len(entries) < need:
        return None
    latest = {}
    for entry in entries:
        latest[entry.item_id] = entry
    total_km = 0.0
    seen_km = False
    energy = {}
    for entry in latest.values():
        effect = entry.effect or {}
        if effect.get("unexplained_km") is not None:
            total_km += effect["unexplained_km"]
            seen_km = True
        if effect.get("unexplained_energy") is not None:
            unit = effect.get("energy_unit")
            energy[unit] = energy.get(unit, 0.0) + effect["unexplained_energy"]
    total_energy = [{"unit": u, "value": round(v, 2)} for u, v in sorted(energy.items())]
    parts = []
    if seen_km:
        parts.append(f"{_num(total_km)} km")
    parts.extend(f"{_num(e['value'], e['unit'])} {e['unit']}" for e in total_energy)
    text = f"Checked {len(entries)} times in {weeks} weeks"
    text += f"; {' and '.join(parts)} unexplained in all." if parts else "."
    return {
        "count": len(entries),
        "weeks": weeks,
        "total_km": round(total_km, 1) if seen_km else None,
        "total_energy": total_energy,
        "text": text,
    }


STATUS_MISSING = (
    "event status not checked: the last energy file had no status column, so cancelled "
    "or refunded rows would have counted"
)


def not_counted_text(row):
    return (
        f"Not counted: {row.status}. {_num(row.quantity, row.unit)} {row.unit} on "
        f"{row.occurred_at.date().isoformat()} ({row.source})."
    )


def energy_status_message(session: Session, owner_id: int) -> tuple:
    latest = session.scalars(
        select(Upload).where(Upload.owner_id == owner_id, Upload.kind == "energy").order_by(Upload.id.desc())
    ).first()
    if latest is None or latest.status_column is None:
        return None, ""
    return latest.status_column, ("" if latest.status_column else STATUS_MISSING)
