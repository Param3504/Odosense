from sqlalchemy import select

from app.engine.explain import withdrawn_reason_text
from app.models import FlagHistory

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


def summaries(session, flags):
    ids = [f.id for f in flags]
    rows = {}
    if ids:
        for row in session.scalars(
            select(FlagHistory).where(FlagHistory.flag_id.in_(ids)).order_by(FlagHistory.at, FlagHistory.id)
        ):
            rows.setdefault(row.flag_id, []).append(row)
    found = {}
    for flag in flags:
        mine = rows.get(flag.id, [])
        times = _times(mine)
        found[flag.id] = {
            "raised_times": times,
            "history": [_entry(r) for r in mine[-SHOWN:]],
            "history_earlier": max(0, len(mine) - SHOWN),
            "returned_text": _text(mine, flag) if times > 1 else None,
        }
    return found
