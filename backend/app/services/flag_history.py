from sqlalchemy import select

from app.engine.explain import withdrawn_reason_text
from app.config import load_settings
from app.models import Flag, FlagHistory

SHOWN = 5


def record(session, owner_id, flag_id, event, at, reason=None, note=None):
    session.add(FlagHistory(owner_id=owner_id, flag_id=flag_id, at=at, event=event, reason=reason, note=note))


def _entry(row):
    return {
        "event": row.event,
        "at": row.at.isoformat(),
        "reason": row.reason,
        "reason_text": withdrawn_reason_text(row.reason),
        "note": row.note,
    }


def _times(rows):
    return max(1, sum(1 for r in rows if r.event == "raised")) + sum(1 for r in rows if r.event == "raised_again")


def _text(rows, flag):
    withdrawn = [r for r in rows if r.event == "withdrawn"]
    text = f"raised again, {_times(rows)} times since {flag.raised_at.date().isoformat()}"
    if withdrawn:
        last = withdrawn[-1]
        reason = withdrawn_reason_text(last.reason) or last.reason or "no reason recorded"
        text += f"; withdrawn on {last.at.date().isoformat()}: {reason}"
    if flag.checked_note:
        text += f"; earlier note: {flag.checked_note}"
    return text


def _earlier(session, flag, close_days):
    from app.services.flags import _overlaps

    subject = (flag.facts or {}).get("subject")
    found = [
        f
        for f in session.scalars(
            select(Flag)
            .where(
                Flag.vehicle_id == flag.vehicle_id,
                Flag.kind == flag.kind,
                Flag.status == "withdrawn",
                Flag.id != flag.id,
            )
            .order_by(Flag.withdrawn_at, Flag.id)
        )
        if (f.facts or {}).get("subject") == subject
        and _overlaps(flag.first_as_of, flag.last_as_of, f.first_as_of, f.last_as_of, close_days)
    ]
    if not found:
        return None
    last = found[-1]
    reason = withdrawn_reason_text(last.withdrawn_reason) or last.withdrawn_reason or "no reason recorded"
    on = last.withdrawn_at.date().isoformat() if last.withdrawn_at else None
    text = (
        f"an earlier flag on this car ({last.first_as_of.isoformat()} to {last.last_as_of.isoformat()}) "
        f"was withdrawn on {on}: {reason}"
    )
    if last.withdrawn_note:
        text += f"; note: {last.withdrawn_note}"
    if last.checked_note:
        text += f"; checked note: {last.checked_note}"
    return {
        "flag_id": last.id,
        "first_as_of": last.first_as_of.isoformat(),
        "last_as_of": last.last_as_of.isoformat(),
        "withdrawn_at": last.withdrawn_at.isoformat() if last.withdrawn_at else None,
        "reason": last.withdrawn_reason,
        "reason_text": withdrawn_reason_text(last.withdrawn_reason),
        "note": last.withdrawn_note,
        "checked_note": last.checked_note,
        "text": text,
    }


def summaries(session, flags):
    ids = [f.id for f in flags]
    rows = {}
    if ids:
        for row in session.scalars(
            select(FlagHistory).where(FlagHistory.flag_id.in_(ids)).order_by(FlagHistory.at, FlagHistory.id)
        ):
            rows.setdefault(row.flag_id, []).append(row)
    found = {}
    closes = {}
    for flag in flags:
        if flag.owner_id not in closes:
            closes[flag.owner_id] = load_settings(session, flag.owner_id).episode_close_days
        mine = rows.get(flag.id, [])
        times = _times(mine)
        found[flag.id] = {
            "raised_times": times,
            "history": [_entry(r) for r in mine[-SHOWN:]],
            "history_earlier": max(0, len(mine) - SHOWN),
            "returned_text": _text(mine, flag) if times > 1 else None,
            "earlier": _earlier(session, flag, closes[flag.owner_id]) if flag.status != "withdrawn" else None,
        }
    return found
