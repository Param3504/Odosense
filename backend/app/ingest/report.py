from dataclasses import dataclass, field


class UploadError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass
class UploadTally:
    total: int = 0
    loaded: int = 0
    duplicates: int = 0
    rejected: int = 0
    overlaps: int = 0
    conflicts: int = 0
    issues: list = field(default_factory=list)
    vehicle_ids: set = field(default_factory=set)
    earliest: object = None

    def issue(self, row_number: int, category: str, reason: str):
        self.issues.append((row_number, category, reason))
        if category == "rejected":
            self.rejected += 1
        elif category == "duplicate":
            self.duplicates += 1
        elif category == "overlap":
            self.overlaps += 1
        elif category == "conflict":
            self.conflicts += 1

    def touch(self, vehicle_id: int, moment):
        self.vehicle_ids.add(vehicle_id)
        if moment is None:
            return
        day = moment.date() if hasattr(moment, "date") else moment
        if self.earliest is None or day < self.earliest:
            self.earliest = day


def build_report(upload, kind: str, tally: UploadTally) -> dict:
    return {
        "upload_id": upload.id,
        "kind": kind,
        "rows_total": tally.total,
        "loaded": tally.loaded,
        "duplicates": tally.duplicates,
        "rejected": tally.rejected,
        "overlaps": tally.overlaps,
        "issues": [
            {"row": row, "category": category, "reason": reason}
            for row, category, reason in tally.issues
        ],
        "vehicles_affected": sorted(tally.vehicle_ids),
        "rebuilt_from": tally.earliest.isoformat() if tally.earliest else None,
    }
