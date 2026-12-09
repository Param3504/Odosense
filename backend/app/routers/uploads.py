from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.ingest.loader import MAX_BYTES, load_file
from app.ingest.parsers import REQUIRED_COLUMNS
from app.ingest.report import UploadError
from app.models import Owner

router = APIRouter()

DEFERRED_KINDS = ("device_seen", "vehicle_events")


@router.post("/uploads/{kind}")
def upload(
    kind: str,
    file: UploadFile = File(...),
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    if kind in DEFERRED_KINDS:
        raise HTTPException(status_code=501, detail=f"upload kind {kind} is not available yet")
    if kind not in REQUIRED_COLUMNS:
        raise HTTPException(status_code=404, detail=f"unknown upload kind {kind}")
    content = file.file.read(MAX_BYTES + 1)
    try:
        return load_file(session, owner.id, kind, file.filename or "upload.csv", content)
    except UploadError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail)
