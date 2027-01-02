from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import func, select

from app.models import EnergyEvent, EnergyNotCounted, EnergyTimeMeaning
from app.services import decisions

MEANINGS = ("start", "end", "not_stated", "date_only", "posted_date")
DATE_MEANINGS = ("date_only", "posted_date")
MAX_LAG_DAYS = 14


def meanings(session, owner_id):
    return {
        row.source: row.meaning
        for row in session.scalars(select(EnergyTimeMeaning).where(EnergyTimeMeaning.owner_id == owner_id))
    }


def _sources(session, owner_id):
    found = set(
        session.scalars(
            select(EnergyEvent.source).where(EnergyEvent.owner_id == owner_id, EnergyEvent.unit == "kWh").distinct()
        )
    )
    found |= set(
        session.scalars(
            select(EnergyNotCounted.source)
            .where(EnergyNotCounted.owner_id == owner_id, EnergyNotCounted.unit == "kWh")
            .distinct()
        )
    )
    return found


def _date_block(name, row, fills):
    if row is None or row.meaning not in DATE_MEANINGS:
        return {"fills_not_checked": 0, "check_text": None}
    kind = "date only" if row.meaning == "date_only" else "posted date"
    text = f"fill time not checked: {kind}"
    if row.meaning == "posted_date" and row.lag_days is None:
        text += "; posting lag not stated, read as one day"
    return {"fills_not_checked": fills, "check_text": text}


def block(session, owner_id):
    rows = {
        row.source: row
        for row in session.scalars(select(EnergyTimeMeaning).where(EnergyTimeMeaning.owner_id == owner_id))
    }
    names = sorted(_sources(session, owner_id) | set(rows))
    unchecked = {
        source: count
        for source, count in session.execute(
            select(EnergyEvent.source, func.count())
            .where(EnergyEvent.owner_id == owner_id, EnergyEvent.time_stated.is_(False))
            .group_by(EnergyEvent.source)
        )
    }
    return {
        "items": [
            {
                "source": name,
                "meaning": rows[name].meaning if name in rows else "not_stated",
                "lag_days": rows[name].lag_days if name in rows else None,
                "set_on": rows[name].set_at.date().isoformat() if name in rows else None,
                "note": rows[name].note if name in rows else None,
                **_date_block(name, rows.get(name), unchecked.get(name, 0)),
            }
            for name in names
        ]
    }


def sources_with_unstated(session, owner_id, source):
    return set(
        session.scalars(
            select(EnergyEvent.vehicle_id).where(
                EnergyEvent.owner_id == owner_id,
                EnergyEvent.source == source,
                EnergyEvent.time_stated.is_(False),
            )
        )
    )


def set_meaning(session, owner_id, source, meaning, note, now, lag_days=None):
    if meaning not in MEANINGS:
        raise HTTPException(
            status_code=422,
            detail="meaning must be start, end, not_stated, date_only or posted_date",
        )
    if lag_days is not None and (meaning != "posted_date" or not 0 <= lag_days <= MAX_LAG_DAYS):
        raise HTTPException(
            status_code=422,
            detail=f"lag_days is accepted only with posted_date, from 0 to {MAX_LAG_DAYS}",
        )
    if meaning not in DATE_MEANINGS and source not in _sources(session, owner_id) | set(meanings(session, owner_id)):
        raise HTTPException(status_code=404, detail="no energy rows from this source")
    row = session.scalars(
        select(EnergyTimeMeaning).where(EnergyTimeMeaning.owner_id == owner_id, EnergyTimeMeaning.source == source)
    ).first()
    before = row.meaning if row is not None else "not_stated"
    before_lag = row.lag_days if row is not None else None
    if before == meaning and before_lag == lag_days:
        raise HTTPException(status_code=409, detail=f"the time meaning of {source} is already {meaning}")
    if row is None:
        row = EnergyTimeMeaning(
            owner_id=owner_id, source=source, meaning=meaning, lag_days=lag_days, set_at=now, note=note
        )
        session.add(row)
    else:
        row.meaning = meaning
        row.lag_days = lag_days
        row.set_at = now
        row.note = note
    session.flush()
    lag = f", lag {lag_days} days" if lag_days is not None else ""
    text = f"Charge time of source {source} set to {meaning}{lag} (before: {before}). Windows and flags are unchanged."
    if meaning in DATE_MEANINGS or before in DATE_MEANINGS:
        text = f"Time of source {source} set to {meaning}{lag} (before: {before}). Fills of this source carry a span, not a time."
    entry = decisions.record(
        session,
        owner_id,
        None,
        "energy_time_meaning",
        ("energy_source", row.id, None),
        meaning,
        note,
        {"source": source, "before": before, "after": meaning, "lag_days": lag_days, "text": text},
        False,
        now,
    )
    return row, entry


def spans_for(session, owner_id, events):
    rows = {
        row.source: row
        for row in session.scalars(select(EnergyTimeMeaning).where(EnergyTimeMeaning.owner_id == owner_id))
    }
    spans = {}
    for event in events:
        if getattr(event, "time_stated", True) is not False:
            continue
        row = rows.get(event.source)
        lag = row.lag_days if row is not None and row.meaning == "posted_date" and row.lag_days else 0
        day = datetime.combine(event.occurred_at.date(), datetime.min.time())
        spans[event.id] = (day - timedelta(days=lag), day + timedelta(days=1))
    return spans
