from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Upload, UploadRefusal


def mostly_rejected(upload: Upload, share: float) -> bool:
    return upload.rows_total > 0 and upload.rows_rejected > share * upload.rows_total


def rejected_text(upload: Upload) -> str:
    return (
        f"{upload.filename} ({upload.kind}): {upload.rows_rejected} of {upload.rows_total} "
        f"rows were rejected; {upload.rows_loaded} loaded."
    )


def refusal_text(refusal: UploadRefusal) -> str:
    return (
        f"{refusal.filename} ({refusal.kind}) was refused on {refusal.refused_at.date().isoformat()}: "
        f"{refusal.reason} Nothing was stored."
    )


def recent_items(session: Session, owner_id: int, limit: int = 5) -> list:
    uploads = list(
        session.scalars(
            select(Upload).where(Upload.owner_id == owner_id).order_by(Upload.id.desc()).limit(limit)
        )
    )
    refusals = list(
        session.scalars(
            select(UploadRefusal)
            .where(UploadRefusal.owner_id == owner_id)
            .order_by(UploadRefusal.id.desc())
            .limit(limit)
        )
    )
    merged = [(u.uploaded_at, 1, u.id, "upload", u) for u in uploads] + [
        (r.refused_at, 0, r.id, "refusal", r) for r in refusals
    ]
    merged.sort(key=lambda m: (m[0], m[1], m[2]), reverse=True)
    return [(m[3], m[4]) for m in merged[:limit]]


def refused_files(session: Session, owner_id: int, share: float) -> dict:
    uploads = list(session.scalars(select(Upload).where(Upload.owner_id == owner_id)))
    refusals = list(session.scalars(select(UploadRefusal).where(UploadRefusal.owner_id == owner_id)))
    latest_good = {}
    events = {}
    for upload in uploads:
        if mostly_rejected(upload, share):
            current = events.get(upload.kind)
            if current is None or upload.uploaded_at > current[0]:
                events[upload.kind] = (upload.uploaded_at, "rejected", upload)
        elif upload.kind not in latest_good or upload.uploaded_at > latest_good[upload.kind]:
            latest_good[upload.kind] = upload.uploaded_at
    for refusal in refusals:
        current = events.get(refusal.kind)
        if current is None or refusal.refused_at > current[0]:
            events[refusal.kind] = (refusal.refused_at, "refused", refusal)
    items = []
    for kind, (at, how, row) in events.items():
        if kind in latest_good and latest_good[kind] >= at:
            continue
        if how == "refused":
            text = (
                f"The last {kind} file ({row.filename}) was refused on {at.date().isoformat()}: {row.reason} "
                "Nothing from it was stored; the report shows the data from before."
            )
            reason = row.reason
        else:
            reason = f"{row.rows_rejected} of {row.rows_total} rows were rejected"
            text = (
                f"The last {kind} file ({row.filename}) on {at.date().isoformat()} had "
                f"{row.rows_rejected} of {row.rows_total} rows rejected."
            )
        items.append(
            {
                "kind": kind,
                "filename": row.filename,
                "at": at.isoformat(),
                "reason": reason,
                "text": text,
                "refused": how == "refused",
            }
        )
    items.sort(key=lambda i: (i["at"], i["kind"]), reverse=True)
    return {"items": items, "text": " ".join(i["text"] for i in items)}
