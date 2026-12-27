from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.ingest.loader import MAX_BYTES, load_file
from app.ingest.parsers import REQUIRED_COLUMNS
from app.ingest.report import UploadError, record_refusal
from app.models import Owner

router = APIRouter()


@router.post("/uploads/{kind}")
def upload(
    kind: str,
    file: UploadFile = File(...),
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    if kind not in REQUIRED_COLUMNS:
        raise HTTPException(status_code=404, detail=f"unknown upload kind {kind}")
    content = file.file.read(MAX_BYTES + 1)
    name = file.filename or "upload.csv"
    try:
        return load_file(session, owner.id, kind, name, content)
    except UploadError as error:
        session.rollback()
        record_refusal(session, owner.id, kind, name, content, error)
        raise HTTPException(status_code=error.status_code, detail=error.detail)
