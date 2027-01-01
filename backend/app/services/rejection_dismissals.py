from sqlalchemy.orm import Session

from app.services.action_refusals import failed, not_found, refuse
from app.models import RejectionDismissal, Vehicle
from app.registration import registration_key
from app.services import decisions
from app.services.rejections import LABELS, coverage, plain
from app.timeutil import now_ist

REVERSED_LIMIT = 20


def _quantity(rows) -> dict:
    found = {}
    for row in rows:
        if row.quantity is not None:
            unit = row.unit or "unit not stated"
            found[unit] = found.get(unit, 0) + row.quantity
    return {unit: round(total, 2) for unit, total in found.items()}


def _km(rows):
    values = [r.km for r in rows if r.km is not None]
    return round(sum(values), 2) if values else None


def _figures(quantity: dict, km) -> str:
    parts = [f"{plain(total)} {unit}" for unit, total in quantity.items()]
    if km is not None:
        parts.append(f"{plain(km)} km")
    return " and ".join(parts)


def _label(code: str, who) -> str:
    return LABELS.get(code, LABELS["other"]) + (f" ({who})" if who else "")


def _who(dismissal, registrations: dict):
    if dismissal.vehicle_id is not None:
        return registrations.get(dismissal.vehicle_id)
    return dismissal.plate_key or None


def block(session: Session, owner, registrations: dict) -> dict:
    cover = coverage(session, owner.id)
    dismissals = sorted(cover.dismissals.values(), key=lambda d: (d.decided_at, d.id), reverse=True)
    active = [d for d in dismissals if d.reversed_at is None]
    reversed_ = [d for d in dismissals if d.reversed_at is not None][:REVERSED_LIMIT]
    items = []
    for dismissal in active + reversed_:
        who = _who(dismissal, registrations)
        figures = _figures(dismissal.quantity, dismissal.km)
        label = _label(dismissal.code, who)
        key = (dismissal.kind, dismissal.code, dismissal.who_key)
        on = dismissal.decided_at.date().isoformat()
        text = f"{dismissal.rows_at_decision} rows rejected for {label}"
        text += f", {figures}" if figures else ""
        if dismissal.reversed_at is None:
            more = cover.more(key)
            text += f", dismissed on {on}: {dismissal.note}"
            if more:
                text += f" ({more} more rows since)"
            reversed_on = None
        else:
            more = None
            reversed_on = dismissal.reversed_at.date().isoformat()
            text += f", dismissed on {on} and taken back on {reversed_on}; the rows count again."
        items.append(
            {
                "id": dismissal.id,
                "kind": dismissal.kind,
                "code": dismissal.code,
                "label": LABELS.get(dismissal.code, LABELS["other"]),
                "registration": registrations.get(dismissal.vehicle_id),
                "plate": dismissal.plate_key,
                "rows": dismissal.rows_at_decision,
                "quantity": dismissal.quantity,
                "km": dismissal.km,
                "note": dismissal.note,
                "on": on,
                "more_since": more,
                "reversed_on": reversed_on,
                "text": text,
            }
        )
    return {"items": items, "text": " ".join(i["text"] for i in items if i["reversed_on"] is None)}


def _fail(session):
    session.rollback()
    failed("The decision could not be applied; nothing was changed.")


def dismiss(session: Session, owner, body) -> RejectionDismissal:
    if body.vehicle_id is not None:
        car = session.get(Vehicle, body.vehicle_id)
        if car is None or car.owner_id != owner.id:
            not_found()
        who = f"v{car.id}"
        plate_key = None
    else:
        plate_key = registration_key(body.plate_key or "")
        who = f"p{plate_key}" if plate_key else ""
        plate_key = plate_key or None
    key = (body.kind, body.code, who)
    cover = coverage(session, owner.id)
    rows = cover.open_rows.get(key, [])
    if not rows:
        refuse(404, "There are no open rejected rows for this group any more; nothing was changed; reload.", reload=True)
    if any(r.unknown_plate_id is not None for r in rows):
        refuse(
            409,
            "These rows belong to a plate that is not in the fleet; use Not ours on the plate instead. "
            "Nothing was changed.",
        )
    if body.expected_rows != len(rows):
        refuse(
            409,
            f"{len(rows)} rows now, you saw {body.expected_rows}; reload the page. Nothing was changed.",
            reload=True,
        )
    per_upload = {}
    for row in rows:
        if row.occurred_on is None:
            per_upload[row.upload_id] = per_upload.get(row.upload_id, 0) + 1
    quantity = _quantity(rows)
    km = _km(rows)
    days = sorted(r.occurred_on for r in rows if r.occurred_on is not None)
    now = now_ist()
    registrations = {car.id: car.registration} if body.vehicle_id is not None else {}
    label = _label(body.code, registrations.get(body.vehicle_id) or plate_key)
    figures = _figures(quantity, km)
    try:
        dismissal = cover.dismissals.get(key)
        if dismissal is None:
            dismissal = RejectionDismissal(owner_id=owner.id, kind=body.kind, code=body.code, who_key=who)
            session.add(dismissal)
        dismissal.vehicle_id = body.vehicle_id
        dismissal.plate_key = plate_key
        dismissal.rows_at_decision = len(rows)
        dismissal.max_unkeyed_per_upload = max(per_upload.values(), default=0)
        dismissal.quantity = quantity
        dismissal.km = km
        dismissal.note = body.note
        dismissal.decided_at = now
        dismissal.reversed_at = None
        session.flush()
        text = f"{len(rows)} rows rejected for {label}" + (f", {figures}" if figures else "") + ", dismissed"
        entry = decisions.record(
            session,
            owner.id,
            body.vehicle_id,
            "rejections_dismissed",
            ("rejection_dismissal", dismissal.id, days[0] if days else None),
            "dismissed",
            body.note,
            {
                "rows": len(rows),
                "kind": body.kind,
                "code": body.code,
                "quantity": quantity,
                "km": km,
                "first_day": days[0].isoformat() if days else None,
                "last_day": days[-1].isoformat() if days else None,
                "uploads": len({r.upload_id for r in rows}),
                "text": text,
            },
            bool(quantity) or km is not None,
            now,
        )
        dismissal.decision_id = entry.id
        session.commit()
    except Exception:
        _fail(session)
    return dismissal


def reverse(session: Session, owner, dismissal_id: int, note: str) -> RejectionDismissal:
    dismissal = session.get(RejectionDismissal, dismissal_id)
    if dismissal is None or dismissal.owner_id != owner.id:
        not_found()
    if dismissal.reversed_at is not None:
        refuse(
            409,
            f"That dismissal was already taken back on {dismissal.reversed_at.date().isoformat()}; "
            "nothing was changed; reload.",
            reload=True,
        )
    now = now_ist()
    try:
        dismissal.reversed_at = now
        entry = decisions.record(
            session,
            owner.id,
            dismissal.vehicle_id,
            "rejections_dismissed",
            ("rejection_dismissal", dismissal.id, None),
            "reversed",
            note,
            {
                "rows": dismissal.rows_at_decision,
                "kind": dismissal.kind,
                "code": dismissal.code,
                "text": (
                    f"Took back the dismissal of {dismissal.rows_at_decision} rows rejected for "
                    f"{LABELS.get(dismissal.code, LABELS['other'])}; they count again"
                ),
            },
            False,
            now,
        )
        session.commit()
    except Exception:
        _fail(session)
    return dismissal
