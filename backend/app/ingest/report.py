import hashlib
from dataclasses import dataclass, field

from app.models import UploadRefusal
from app.timeutil import now_ist


HELD_MESSAGE = (
    "Some rows were held because their registration looks like a car you already have. "
    "They were not loaded and not rejected. Answer each match at POST /registration-matches/{id}, "
    "then upload the same file again."
)


REBUILD_FAILED_MESSAGE = (
    "The file is stored, but rebuilding the report failed, so the report does not include it yet. "
    "Run POST /rebuild to try again."
)


class UploadError(Exception):
    def __init__(self, status_code: int, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


VALUE_MAX = 80


def record_refusal(session, owner_id: int, kind: str, filename: str, content: bytes, error: UploadError):
    detail = error.detail
    if isinstance(detail, dict):
        code = detail["code"]
        reason = detail["message"]
        column = detail.get("column")
        line = detail.get("line")
        value = detail.get("value")
        accepted = detail.get("accepted")
    else:
        code, reason, column, line, value, accepted = "file", str(detail), None, None, None, None
    session.add(
        UploadRefusal(
            owner_id=owner_id,
            kind=kind,
            filename=filename[:255],
            sha256=hashlib.sha256(content).hexdigest(),
            refused_at=now_ist(),
            status_code=error.status_code,
            code=code,
            reason=reason,
            column=column,
            line=line,
            value=None if value is None else str(value)[:VALUE_MAX],
            accepted=accepted,
        )
    )
    session.commit()


@dataclass
class UploadTally:
    total: int = 0
    loaded: int = 0
    duplicates: int = 0
    rejected: int = 0
    overlaps: int = 0
    conflicts: int = 0
    matched: int = 0
    held: int = 0
    not_counted: int = 0
    not_counted_rows: list = field(default_factory=list)
    conflict_items: list = field(default_factory=list)
    conflict_records: list = field(default_factory=list)
    overlap_records: list = field(default_factory=list)
    new_matches: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    codes: list = field(default_factory=list)
    row_events: list = field(default_factory=list)
    vehicle_ids: set = field(default_factory=set)
    earliest: object = None
    fills: dict = field(default_factory=dict)
    car_rows: dict = field(default_factory=dict)

    def count_car_row(self, vehicle, line, rejection):
        entry = self.car_rows.setdefault(
            vehicle.id,
            {"vehicle": vehicle, "rows": 0, "refused": 0, "first_line": None, "says": []},
        )
        entry["rows"] += 1
        code = getattr(rejection, "code", None)
        if code is None:
            return
        entry["refused"] += 1
        if entry["first_line"] is None:
            entry["first_line"] = line
        if rejection.says not in entry["says"]:
            entry["says"].append(rejection.says)

    def count_fill(self, vehicle, stated):
        entry = self.fills.setdefault(
            vehicle.id,
            {"vehicle_id": vehicle.id, "registration": vehicle.registration, "full": 0, "partial": 0, "not_stated": 0},
        )
        entry["not_stated" if stated is None else ("full" if stated else "partial")] += 1

    def issue(self, row_number: int, category: str, reason: str, code: str = "other"):
        self.issues.append((row_number, category, reason))
        self.codes.append(code)
        if category == "rejected":
            self.rejected += 1
        elif category == "duplicate":
            self.duplicates += 1
        elif category == "overlap":
            self.overlaps += 1
        elif category == "conflict":
            self.conflicts += 1
        elif category == "matched":
            self.matched += 1
        elif category == "held":
            self.held += 1

    def touch(self, vehicle_id: int, moment):
        self.vehicle_ids.add(vehicle_id)
        if moment is None:
            return
        day = moment.date() if hasattr(moment, "date") else moment
        if self.earliest is None or day < self.earliest:
            self.earliest = day


FILLS_NO_COLUMN = (
    "This file has no is_full values. Every fill was read as a full fill, which is how a missing "
    "value is read. If some of these fills were partial, add an is_full column (true or false); "
    "energy gaps are judged between full fills."
)
FILLS_NONE_FULL = (
    "No row in this file is marked as a full fill; energy cannot be judged from it until at least one is."
)


def fills_summary(tally: UploadTally, column_present: bool) -> dict:
    cars = sorted(tally.fills.values(), key=lambda e: (e["registration"], e["vehicle_id"]))
    full = sum(c["full"] for c in cars)
    partial = sum(c["partial"] for c in cars)
    not_stated = sum(c["not_stated"] for c in cars)
    total = full + partial + not_stated
    message = ""
    if not_stated and not full and not partial:
        message = FILLS_NO_COLUMN
    elif partial and not full and not not_stated:
        message = FILLS_NONE_FULL
    elif not_stated and (full or partial):
        message = f"{not_stated} of {total} rows have no is_full value and were read as full."
    return {
        "column_present": column_present,
        "full": full,
        "partial": partial,
        "not_stated": not_stated,
        "by_car": cars,
        "message": message,
    }


def car_refusals(tally) -> list:
    items = []
    for entry in sorted(tally.car_rows.values(), key=lambda e: e["vehicle"].id):
        if entry["rows"] < 2 or entry["refused"] != entry["rows"]:
            continue
        vehicle = entry["vehicle"]
        says = " and ".join(entry["says"])
        items.append(
            {
                "vehicle_id": vehicle.id,
                "registration": vehicle.registration,
                "rows": entry["rows"],
                "first_line": entry["first_line"],
                "file_says": says,
                "car_is": vehicle.energy_type,
                "text": (
                    f"All {entry['rows']} fills for {vehicle.registration} were refused: the file says "
                    f"{says}, the car is recorded as {vehicle.energy_type}. If the car record is wrong, "
                    f"correct it (POST /vehicles/{vehicle.id}/type-correction) and upload again. "
                    f"First refused line: {entry['first_line']}."
                ),
            }
        )
    return items


def build_report(upload, kind: str, tally: UploadTally, dates_read=None, numbers_read=None) -> dict:
    from app.services.conflicts import conflict_message

    report = {
        "upload_id": upload.id,
        "kind": kind,
        "rows_total": tally.total,
        "loaded": tally.loaded,
        "duplicates": tally.duplicates,
        "rejected": tally.rejected,
        "overlaps": tally.overlaps,
        "conflicts": tally.conflicts,
        "conflict_rows": tally.conflict_items[:20],
        "conflict_message": conflict_message(tally),
        "matched": tally.matched,
        "held": tally.held,
        "message": HELD_MESSAGE if tally.held else None,
        "issues": [
            {"row": row, "category": category, "reason": reason}
            for row, category, reason in tally.issues
        ],
        "vehicles_affected": sorted(tally.vehicle_ids),
        "rebuilt_from": tally.earliest.isoformat() if tally.earliest else None,
        "dates_read": dates_read,
        "numbers_read": numbers_read,
        "rebuild_state": upload.rebuild_state,
        "rebuild_message": REBUILD_FAILED_MESSAGE if upload.rebuild_state == "failed" else None,
    }
    if kind == "trips":
        report["distance_unit"] = "km"
    if kind == "energy":
        report["rows_not_counted"] = tally.not_counted
        report["status_column"] = upload.status_column
        report["fills_read"] = upload.fills_read
        report["car_refusals"] = upload.car_refusals or []
    return report
