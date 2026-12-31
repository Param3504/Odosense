from fastapi import HTTPException
from sqlalchemy import select

from app.models import EnergyEvent, EnergyNotCounted, EnergyTimeMeaning
from app.services import decisions

MEANINGS = ("start", "end", "not_stated")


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


def block(session, owner_id):
    rows = {
        row.source: row
        for row in session.scalars(select(EnergyTimeMeaning).where(EnergyTimeMeaning.owner_id == owner_id))
    }
    names = sorted(_sources(session, owner_id) | set(rows))
    return {
        "items": [
            {
                "source": name,
                "meaning": rows[name].meaning if name in rows else "not_stated",
                "set_on": rows[name].set_at.date().isoformat() if name in rows else None,
                "note": rows[name].note if name in rows else None,
            }
            for name in names
        ]
    }


def set_meaning(session, owner_id, source, meaning, note, now):
    if meaning not in MEANINGS:
        raise HTTPException(status_code=422, detail="meaning must be start, end or not_stated")
    if source not in _sources(session, owner_id) | set(meanings(session, owner_id)):
        raise HTTPException(status_code=404, detail="no energy rows from this source")
    row = session.scalars(
        select(EnergyTimeMeaning).where(EnergyTimeMeaning.owner_id == owner_id, EnergyTimeMeaning.source == source)
    ).first()
    before = row.meaning if row is not None else "not_stated"
    if before == meaning:
        raise HTTPException(status_code=409, detail=f"the time meaning of {source} is already {meaning}")
    if row is None:
        row = EnergyTimeMeaning(owner_id=owner_id, source=source, meaning=meaning, set_at=now, note=note)
        session.add(row)
    else:
        row.meaning = meaning
        row.set_at = now
        row.note = note
    session.flush()
    text = f"Charge time of source {source} set to {meaning} (before: {before}). Windows and flags are unchanged."
    entry = decisions.record(
        session,
        owner_id,
        None,
        "energy_time_meaning",
        ("energy_source", row.id, None),
        meaning,
        note,
        {"source": source, "before": before, "after": meaning, "text": text},
        False,
        now,
    )
    return row, entry
