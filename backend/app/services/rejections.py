import hashlib
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.ingest.parsers import NUMBER_SHAPE, TIME_SHAPE
from app.models import RejectionDismissal, UnknownPlate, Upload, UploadRejection
from app.registration import registration_key
from app.services.holds import sync_hold_marks
from app.services.refusals import mostly_rejected
from app.timeutil import now_ist, to_ist

TIME_COLUMN = {
    "odometer": "recorded_at",
    "trips": "started_at",
    "energy": "occurred_at",
    "device_seen": "seen_on",
    "vehicle_events": "effective_at",
}
KM_COLUMN = {"odometer": "reading_km", "trips": "distance_km"}
CODES = (
    "unknown_registration",
    "invalid_registration",
    "unit_mismatch",
    "type_mismatch",
    "overlap",
    "bad_value",
    "unknown_source",
    "fleet_limit",
    "device",
    "other",
)
LABELS = {
    "unknown_registration": "unknown registration",
    "invalid_registration": "invalid registration",
    "unit_mismatch": "unit does not fit the car",
    "type_mismatch": "fuel type does not fit the car",
    "overlap": "overlaps a stored trip",
    "bad_value": "value not accepted",
    "unknown_source": "unknown source",
    "fleet_limit": "fleet limit reached",
    "device": "device belongs to another car",
    "other": "other reason",
}


def _cell(row, name):
    return (row.get(name) or "").strip()


def _number(row, name):
    raw = _cell(row, name)
    if not raw or not NUMBER_SHAPE.fullmatch(raw):
        return None
    return float(raw)


def _moment(row, kind):
    column = TIME_COLUMN.get(kind)
    if column is None:
        return None
    raw = _cell(row, column)
    if kind == "device_seen":
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None
    if not raw or not TIME_SHAPE.fullmatch(raw):
        return None
    try:
        return to_ist(datetime.fromisoformat(raw))
    except ValueError:
        return None


def row_key(kind: str, raw_plate: str, moment) -> str:
    stamp = moment.replace(microsecond=0).isoformat() if moment is not None else ""
    return hashlib.sha256(f"{kind}|{registration_key(raw_plate)}|{stamp}".encode()).hexdigest()


def row_facts(kind: str, row: dict, raw_plate: str) -> dict:
    moment = _moment(row, kind)
    facts = {
        "row_key": row_key(kind, raw_plate, moment),
        "occurred_on": moment.date() if moment is not None else None,
        "quantity": None,
        "unit": None,
        "km": None,
    }
    if kind == "energy":
        facts["quantity"] = _number(row, "quantity")
        facts["unit"] = _cell(row, "unit") or None
    if kind in KM_COLUMN:
        facts["km"] = _number(row, KM_COLUMN[kind])
    return facts


def note_row(
    tally, kind: str, line: int, row: dict, raw_plate: str, car, mark: int, loaded_before: int, overlaps_before: int, new_plate: bool = False
):
    facts = row_facts(kind, row, raw_plate)
    settled = tally.loaded > loaded_before
    for category, code in zip(
        [issue[1] for issue in tally.issues[mark:]], tally.codes[mark:]
    ):
        if category in ("duplicate", "conflict"):
            settled = True
    if settled:
        tally.row_events.append(("settled", kind, facts["row_key"]))
    recorded_overlap = len(tally.overlap_records) > overlaps_before
    for index in range(mark, len(tally.issues)):
        category = tally.issues[index][1]
        code = tally.codes[index]
        if category not in ("rejected", "overlap"):
            continue
        if category == "overlap" and recorded_overlap:
            continue
        tally.row_events.append(
            (
                "rejected",
                kind,
                {
                    **facts,
                    "line": line,
                    "code": code if code in CODES else "other",
                    "vehicle_id": car.id if car is not None else None,
                    "plate": raw_plate[:32] or None,
                    "plate_key": registration_key(raw_plate) if new_plate and code == "unknown_registration" else None,
                },
            )
        )


def touch_plate(session: Session, owner_id: int, key: str, typed: str, now, new_row: bool):
    plate = session.scalars(
        select(UnknownPlate).where(UnknownPlate.owner_id == owner_id, UnknownPlate.plate_key == key)
    ).first()
    if plate is None:
        plate = UnknownPlate(
            owner_id=owner_id,
            plate_key=key,
            plate=(typed or key)[:32],
            state="open",
            reopened=False,
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(plate)
        session.flush()
        return plate
    plate.last_seen_at = now
    if plate.state == "ignored" and new_row:
        plate.reopened = True
    return plate


def write_events(session: Session, owner_id: int, upload_id: int, tally):
    now = now_ist()
    touched = False
    for event in tally.row_events:
        if event[0] == "settled":
            _, kind, key = event
            session.execute(
                update(UploadRejection)
                .where(
                    UploadRejection.owner_id == owner_id,
                    UploadRejection.kind == kind,
                    UploadRejection.row_key == key,
                    UploadRejection.state == "open",
                    UploadRejection.upload_id != upload_id,
                )
                .values(state="cleared", cleared_upload_id=upload_id, cleared_at=now)
            )
            continue
        _, kind, facts = event
        plate = None
        if facts["plate_key"]:
            repeat = session.scalar(
                select(UploadRejection.id)
                .where(
                    UploadRejection.owner_id == owner_id,
                    UploadRejection.kind == kind,
                    UploadRejection.row_key == facts["row_key"],
                )
                .limit(1)
            )
            plate = touch_plate(session, owner_id, facts["plate_key"], facts["plate"], now, repeat is None)
            touched = True
        session.execute(
            update(UploadRejection)
            .where(
                UploadRejection.owner_id == owner_id,
                UploadRejection.kind == kind,
                UploadRejection.row_key == facts["row_key"],
                UploadRejection.state == "open",
                UploadRejection.upload_id != upload_id,
            )
            .values(state="superseded")
        )
        session.add(
            UploadRejection(
                owner_id=owner_id,
                upload_id=upload_id,
                kind=kind,
                line=facts["line"],
                code=facts["code"],
                vehicle_id=facts["vehicle_id"],
                unknown_plate_id=plate.id if plate is not None else None,
                plate=facts["plate"],
                row_key=facts["row_key"],
                quantity=facts["quantity"],
                unit=facts["unit"],
                km=facts["km"],
                occurred_on=facts["occurred_on"],
                state="open",
                created_at=now,
            )
        )
    session.flush()
    if touched:
        sync_hold_marks(session, owner_id, now.date())


MAX_GROUPS = 10
HEADLINE_LIMIT = 5


def who_key(row) -> str:
    if row.vehicle_id is not None:
        return f"v{row.vehicle_id}"
    key = registration_key(row.plate or "")
    return f"p{key}" if key else ""


def group_key(row) -> tuple:
    return (row.kind, row.code, who_key(row))


class Coverage:
    def __init__(self, dismissals, open_rows, covered):
        self.dismissals = dismissals
        self.open_rows = open_rows
        self.covered = covered

    def active(self, key):
        found = self.dismissals.get(key)
        return found if found is not None and found.reversed_at is None else None

    def more(self, key) -> int:
        return sum(1 for r in self.open_rows.get(key, []) if r.id not in self.covered)

    def dismissible(self, key) -> bool:
        rows = self.open_rows.get(key, [])
        return bool(rows) and all(r.unknown_plate_id is None for r in rows)


def covered_ids(session: Session, owner_id: int, dismissal, rows: list) -> set:
    known = set()
    for row in session.scalars(
        select(UploadRejection).where(
            UploadRejection.owner_id == owner_id,
            UploadRejection.kind == dismissal.kind,
            UploadRejection.code == dismissal.code,
            UploadRejection.created_at <= dismissal.decided_at,
        )
    ):
        if who_key(row) == dismissal.who_key:
            known.add(row.row_key)
    covered = set()
    unkeyed = {}
    for row in rows:
        if row.created_at <= dismissal.decided_at:
            covered.add(row.id)
        elif row.occurred_on is not None:
            if row.row_key in known:
                covered.add(row.id)
        else:
            unkeyed.setdefault(row.upload_id, []).append(row)
    for upload_rows in unkeyed.values():
        for row in sorted(upload_rows, key=lambda r: (r.line, r.id))[: dismissal.max_unkeyed_per_upload]:
            covered.add(row.id)
    return covered


def coverage(session: Session, owner_id: int) -> Coverage:
    dismissals = {
        (d.kind, d.code, d.who_key): d
        for d in session.scalars(select(RejectionDismissal).where(RejectionDismissal.owner_id == owner_id))
    }
    open_rows = {}
    for row in session.scalars(
        select(UploadRejection)
        .where(UploadRejection.owner_id == owner_id, UploadRejection.state == "open")
        .order_by(UploadRejection.id)
    ):
        open_rows.setdefault(group_key(row), []).append(row)
    covered = set()
    for key, dismissal in dismissals.items():
        if dismissal.reversed_at is None and key in open_rows:
            covered |= covered_ids(session, owner_id, dismissal, open_rows[key])
    return Coverage(dismissals, open_rows, covered)


def plain(value) -> str:
    rounded = round(value, 2)
    return str(int(rounded)) if rounded == int(rounded) else str(rounded)


def _figures(group) -> str:
    parts = [f"{plain(total)} {unit}" for unit, total in group["quantity"].items()]
    if group["not_read"]:
        parts.append("quantity not read" if not parts and group["not_read"] == group["rows"] else f"{group['not_read']} not read")
    if group["km"] is not None:
        parts.append(f"{plain(group['km'])} km")
    return " and ".join(parts)


def _groups(rows: list, registrations: dict) -> tuple:
    found = {}
    for row in rows:
        who = row.vehicle_id if row.vehicle_id is not None else registration_key(row.plate or "")
        group = found.setdefault(
            (row.code, who),
            {
                "code": row.code,
                "label": LABELS.get(row.code, LABELS["other"]),
                "rows": 0,
                "open": 0,
                "vehicle_id": row.vehicle_id,
                "registration": registrations.get(row.vehicle_id),
                "plate": row.plate,
                "quantity": {},
                "not_read": 0,
                "km": None,
                "first_line": row.line,
                "first_day": None,
                "last_day": None,
                "kind": row.kind,
                "who_key": who_key(row),
            },
        )
        group["rows"] += 1
        group["open"] += 1 if row.state == "open" else 0
        group["first_line"] = min(group["first_line"], row.line)
        if row.kind == "energy":
            if row.quantity is None:
                group["not_read"] += 1
            else:
                unit = row.unit or "unit not stated"
                group["quantity"][unit] = group["quantity"].get(unit, 0) + row.quantity
        if row.kind == "trips" and row.km is not None:
            group["km"] = (group["km"] or 0) + row.km
        if row.occurred_on is not None:
            if group["first_day"] is None or row.occurred_on < group["first_day"]:
                group["first_day"] = row.occurred_on
            if group["last_day"] is None or row.occurred_on > group["last_day"]:
                group["last_day"] = row.occurred_on
    groups = sorted(found.values(), key=lambda g: (-g["rows"], g["code"], g["first_line"]))
    for group in groups:
        group["quantity"] = {unit: round(total, 2) for unit, total in group["quantity"].items()}
        figures = _figures(group)
        group["text"] = f"{group['rows']} rows rejected: {group['label']}" + (f", {figures}." if figures else ".")
        group["first_day"] = group["first_day"].isoformat() if group["first_day"] else None
        group["last_day"] = group["last_day"].isoformat() if group["last_day"] else None
        del group["not_read"]
    return groups[:MAX_GROUPS], max(0, len(groups) - MAX_GROUPS)


def _public(group: dict, cover: Coverage) -> dict:
    key = (group.pop("kind"), group["code"], group.pop("who_key"))
    active = cover.active(key)
    dismissal = None
    if active is not None:
        dismissal = {
            "id": active.id,
            "on": active.decided_at.date().isoformat(),
            "note": active.note,
            "more": cover.more(key),
        }
    dismiss = None
    if cover.dismissible(key):
        dismiss = {
            "kind": key[0],
            "code": key[1],
            "vehicle_id": group["vehicle_id"],
            "plate_key": registration_key(group["plate"] or "") if group["vehicle_id"] is None else None,
            "rows": len(cover.open_rows[key]),
        }
    group["dismissal"] = dismissal
    group["dismiss"] = dismiss
    return group


def upload_block(rows: list, registrations: dict, cover: Coverage) -> dict:
    groups, more = _groups(rows, registrations)
    open_rows = sum(1 for r in rows if r.state == "open")
    dismissed = sum(1 for r in rows if r.id in cover.covered)
    text = " ".join(g["text"] for g in groups)
    if rows:
        text = f"{text} {open_rows} still not loaded"
        text += f" ({dismissed} dismissed)." if dismissed else "."
    return {
        "rows": len(rows),
        "open": open_rows,
        "cleared": sum(1 for r in rows if r.state == "cleared"),
        "dismissed": dismissed,
        "groups": [_public(g, cover) for g in groups],
        "more_groups": more,
        "text": text,
    }


def blocks_for(session: Session, owner_id: int, upload_ids: list, registrations: dict) -> dict:
    cover = coverage(session, owner_id)
    by_upload = {upload_id: [] for upload_id in upload_ids}
    if upload_ids:
        for row in session.scalars(
            select(UploadRejection)
            .where(UploadRejection.owner_id == owner_id, UploadRejection.upload_id.in_(upload_ids))
            .order_by(UploadRejection.id)
        ):
            by_upload[row.upload_id].append(row)
    return {upload_id: upload_block(rows, registrations, cover) for upload_id, rows in by_upload.items()}


def headline_block(session: Session, owner_id: int, settings, registrations: dict) -> dict:
    uploads = list(
        session.scalars(select(Upload).where(Upload.owner_id == owner_id).order_by(Upload.id.desc()))
    )
    ignored = {
        p.id: p.decided_at
        for p in session.scalars(
            select(UnknownPlate).where(UnknownPlate.owner_id == owner_id, UnknownPlate.state == "ignored")
        )
    }
    known = {plate_id: set() for plate_id in ignored}
    if ignored:
        for row in session.scalars(
            select(UploadRejection).where(UploadRejection.unknown_plate_id.in_(list(ignored)))
        ):
            if row.created_at <= ignored[row.unknown_plate_id]:
                known[row.unknown_plate_id].add(row.row_key)
    cover = coverage(session, owner_id)
    open_rows = {}
    for row in session.scalars(
        select(UploadRejection).where(UploadRejection.owner_id == owner_id, UploadRejection.state == "open")
    ):
        if row.unknown_plate_id in ignored and row.row_key in known[row.unknown_plate_id]:
            continue
        if row.id in cover.covered:
            continue
        open_rows.setdefault(row.upload_id, []).append(row)
    items = []
    for upload in uploads:
        rows = open_rows.get(upload.id, [])
        if not rows or mostly_rejected(upload, settings.upload_reject_share):
            continue
        if len(rows) < settings.reject_line_count and len(rows) < settings.reject_line_share * upload.rows_total:
            continue
        groups, more = _groups(rows, registrations)
        described = []
        for group in groups:
            who = group["registration"] or group["plate"]
            rest = group["text"].rstrip(".").replace(f"{group['rows']} rows rejected: ", "")
            line = f"{group['rows']} rows, {rest}" + (f" ({who})" if who else "")
            dismissed = cover.active((group["kind"], group["code"], group["who_key"]))
            if dismissed is not None:
                line += (
                    f" ({group['rows']} more rows since you dismissed this on "
                    f"{dismissed.decided_at.date().isoformat()})"
                )
            described.append(line)
        text = (
            f"The {upload.kind} file {upload.filename} of {upload.uploaded_at.date().isoformat()} had "
            f"{len(rows)} of {upload.rows_total} rows rejected and not loaded: {'; '.join(described)}."
        )
        items.append(
            {
                "upload_id": upload.id,
                "kind": upload.kind,
                "filename": upload.filename,
                "at": upload.uploaded_at.isoformat(),
                "rows_total": upload.rows_total,
                "open": len(rows),
                "text": text,
            }
        )
        if len(items) == HEADLINE_LIMIT:
            break
    return {"items": items, "text": " ".join(i["text"] for i in items)}


def open_by_car(session: Session, owner_id: int) -> dict:
    cover = coverage(session, owner_id)
    found = {}
    for row in session.scalars(
        select(UploadRejection)
        .where(
            UploadRejection.owner_id == owner_id,
            UploadRejection.state == "open",
            UploadRejection.vehicle_id.is_not(None),
        )
        .order_by(UploadRejection.id)
    ):
        if row.id in cover.covered:
            continue
        found.setdefault(row.vehicle_id, []).append(row)
    out = {}
    for vehicle_id, rows in found.items():
        groups, _ = _groups(rows, {})
        quantity = {}
        for group in groups:
            for unit, total in group["quantity"].items():
                quantity[unit] = round(quantity.get(unit, 0) + total, 2)
        km = sum(r.km for r in rows if r.kind == "trips" and r.km is not None) or None
        reasons = ", ".join(sorted({LABELS.get(r.code, LABELS["other"]) for r in rows}))
        text = f"{len(rows)} rows for this car were rejected and not loaded ({reasons})"
        out[vehicle_id] = {"rows": len(rows), "quantity": quantity, "km": km, "text": text}
    return out
