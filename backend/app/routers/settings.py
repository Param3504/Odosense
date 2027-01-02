from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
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
    loosens,
    effective_settings,
    stored_overrides,
    validate_settings,
)
from app.db import get_session
from pydantic import BaseModel, ConfigDict

from app.notes import NOTE_MAX, RequiredNote
from app.models import Owner, OwnerSetting, Vehicle
from app.services import decisions, starting_values
from app.services.rebuild import rebuild_with_summary
from app.services.settings_log import build_effect, choice_for, last_changes, stale_car_count, updated_dates
from app.timeutil import now_ist

router = APIRouter()


def settings_in_force(session, owner_id):
    overrides = stored_overrides(session, owner_id)
    defaults = Settings()
    items = []
    dates = updated_dates(session, owner_id)
    last = last_changes(session, owner_id)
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
                "changed_on": dates.get(key) if key in overrides else None,
                "last_change": last.get(key),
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
    body = {k: v for k, v in body.items() if k != "note"}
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


class ReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: RequiredNote


@router.post("/settings/starting-values/reviewed")
def starting_values_reviewed(
    body: ReviewBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    now = now_ist()
    entry = decisions.record(
        session,
        owner.id,
        None,
        starting_values.NOTE,
        ("starting_values", owner.id, None),
        "reviewed",
        body.note,
        {"text": starting_values.REVIEW_TEXT},
        False,
        now,
    )
    session.commit()
    return {"decision_id": entry.id, "reviewed_on": now.date().isoformat(), "text": starting_values.REVIEW_TEXT}


@router.put("/settings")
def put_settings(
    body: dict[str, Any] = Body(...),
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    body = dict(body)
    has_note = "note" in body
    raw_note = body.pop("note", None)
    if has_note and raw_note is not None and not isinstance(raw_note, str):
        return JSONResponse(
            status_code=422,
            content={"errors": [{"key": "note", "message": "note must be text", "min": None, "max": None, "got": raw_note}]},
        )
    note = raw_note.strip() if isinstance(raw_note, str) and raw_note.strip() else None
    if has_note and not body:
        return JSONResponse(
            status_code=422,
            content={
                "errors": [
                    {"key": "note", "message": "no setting in the request", "min": None, "max": None, "got": raw_note}
                ]
            },
        )
    if note is not None and len(note) > NOTE_MAX:
        return JSONResponse(
            status_code=422,
            content={
                "errors": [
                    {
                        "key": "note",
                        "message": f"the note must be at most {NOTE_MAX} characters",
                        "min": None,
                        "max": NOTE_MAX,
                        "got": None,
                    }
                ]
            },
        )
    current, errors, merged = _validated(session, owner, body)
    if errors:
        return JSONResponse(status_code=422, content={"errors": errors})
    defaults = Settings()
    for key in list(merged):
        if key in body and merged[key] == getattr(defaults, key):
            del merged[key]
    changed = []
    for key in body:
        before = current.get(key, getattr(defaults, key))
        after = merged.get(key, getattr(defaults, key))
        if before != after:
            changed.append((key, before, after))
    needing = [key for key, before, after in changed if loosens(key, before, after)]
    if needing and note is None:
        return JSONResponse(
            status_code=422,
            content={
                "errors": [
                    {"key": key, "message": "a note is required: say why", "min": None, "max": None, "got": None}
                    for key in needing
                ]
            },
        )
    now = now_ist()
    as_of = now.date()
    stale_before = stale_car_count(session, owner.id, as_of, int(current.get("stale_days", defaults.stale_days)))
    withdrawn_note = _change_note(current, merged, body)
    if note is not None:
        withdrawn_note = f"{', '.join(k for k, _, _ in changed)}: {note}" if changed else note
    stored = {
        row.key: row
        for row in session.scalars(select(OwnerSetting).where(OwnerSetting.owner_id == owner.id))
    }
    try:
        for key in body:
            row = stored.get(key)
            if key in merged:
                if row is None:
                    session.add(
                        OwnerSetting(owner_id=owner.id, key=key, value=float(merged[key]), updated_at=now)
                    )
                elif row.value != float(merged[key]):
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
            change_note=withdrawn_note,
            commit=False,
        )
        stale_after = stale_car_count(
            session, owner.id, as_of, int(merged.get("stale_days", defaults.stale_days))
        )
        for key, before, after in changed:
            effect = build_effect(
                key,
                before,
                after,
                getattr(defaults, key),
                result["summary"],
                stale_before,
                stale_after,
                len(changed) - 1,
            )
            decisions.record(
                session,
                owner.id,
                None,
                "setting_changed",
                ("setting", None, as_of),
                choice_for(before, after, getattr(defaults, key)),
                note,
                effect,
                effect["loosens"],
                now,
            )
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the settings could not be changed; nothing was changed")
    return {**result["summary"], "settings": settings_in_force(session, owner.id)}
