from typing import Any

from fastapi import APIRouter, Body, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.config import (
    READ_ONLY_KEYS,
    SETTING_RANGES,
    SETTING_KEYS,
    Settings,
    _plain,
    effective_settings,
    stored_overrides,
    validate_settings,
)
from app.db import get_session
from app.models import Owner, OwnerSetting, Vehicle
from app.services.rebuild import rebuild_with_summary
from app.timeutil import now_ist

router = APIRouter()


def settings_in_force(session, owner_id):
    overrides = stored_overrides(session, owner_id)
    defaults = Settings()
    items = []
    for key in SETTING_KEYS:
        default = getattr(defaults, key)
        low, high, integer = SETTING_RANGES.get(key, (None, None, None))
        items.append(
            {
                "key": key,
                "value": _plain(overrides.get(key, default)),
                "default": _plain(default),
                "overridden": key in overrides,
                "min": low,
                "max": high,
                "integer": integer,
                "read_only": key in READ_ONLY_KEYS,
            }
        )
    return items


def _validated(session, owner, body):
    current = stored_overrides(session, owner.id)
    errors, merged = validate_settings(current, body)
    return current, errors, merged


def _change_note(current, merged, body):
    defaults = Settings()
    parts = []
    for key in body:
        old = current.get(key, getattr(defaults, key, None))
        new = merged.get(key, getattr(defaults, key, None))
        if old != new:
            parts.append(f"{key} {_plain(old)} to {_plain(new)}")
    return "; ".join(parts) if parts else "no setting changed"


def _vehicle_ids(session, owner):
    return set(session.scalars(select(Vehicle.id).where(Vehicle.owner_id == owner.id)))


@router.get("/settings")
def get_settings(owner: Owner = Depends(current_owner), session: Session = Depends(get_session)):
    return settings_in_force(session, owner.id)


@router.post("/settings/preview")
def preview_settings(
    body: dict[str, Any] = Body(...),
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    current, errors, merged = _validated(session, owner, body)
    if errors:
        return JSONResponse(status_code=422, content={"errors": errors})
    result = rebuild_with_summary(
        session,
        owner.id,
        _vehicle_ids(session, owner),
        None,
        now_ist(),
        "settings_changed",
        settings=effective_settings(merged),
        dry_run=True,
        change_note=_change_note(current, merged, body),
    )
    return result["summary"]


@router.put("/settings")
def put_settings(
    body: dict[str, Any] = Body(...),
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    current, errors, merged = _validated(session, owner, body)
    if errors:
        return JSONResponse(status_code=422, content={"errors": errors})
    now = now_ist()
    note = _change_note(current, merged, body)
    stored = {
        row.key: row
        for row in session.scalars(select(OwnerSetting).where(OwnerSetting.owner_id == owner.id))
    }
    for key in body:
        row = stored.get(key)
        if key in merged:
            if row is None:
                session.add(
                    OwnerSetting(owner_id=owner.id, key=key, value=float(merged[key]), updated_at=now)
                )
            else:
                row.value = float(merged[key])
                row.updated_at = now
        elif row is not None:
            session.delete(row)
    session.flush()
    result = rebuild_with_summary(
        session,
        owner.id,
        _vehicle_ids(session, owner),
        None,
        now,
        "settings_changed",
        settings=effective_settings(merged),
        change_note=note,
    )
    return {**result["summary"], "settings": settings_in_force(session, owner.id)}
