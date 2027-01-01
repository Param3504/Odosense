from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.action_refusals import item, item_words, not_found, refuse
from app.auth import current_owner
from app.db import get_session
from app.models import Owner, RegistrationMatch, Vehicle, VehicleAlias
from app.services import decisions
from app.timeutil import now_ist

router = APIRouter()


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["same_car", "different_car"]
    note: str | None = Field(default=None, max_length=200)


def log_match(session: Session, owner_id: int, match: RegistrationMatch, choice: str, note, now):
    candidate = session.get(Vehicle, match.candidate_vehicle_id)
    decisions.record(
        session,
        owner_id,
        match.candidate_vehicle_id,
        "registration_match",
        ("registration", match.id, match.created_at.date()),
        choice,
        note,
        {
            "registration": match.raw_registration,
            "candidate": candidate.registration,
            "rows_held": match.rows_held,
        },
        False,
        now,
    )


def shape(match: RegistrationMatch, candidate: Vehicle) -> dict:
    return {
        "id": match.id,
        "registration_key": match.registration_key,
        "raw_registration": match.raw_registration,
        "candidate_vehicle_id": match.candidate_vehicle_id,
        "candidate_registration": candidate.registration,
        "status": match.status,
        "rows_held": match.rows_held,
        "created_at": match.created_at.isoformat(),
    }


@router.get("/registration-matches")
def list_matches(
    status: Literal["pending", "same_car", "different_car"] | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    query = (
        select(RegistrationMatch, Vehicle)
        .join(Vehicle, Vehicle.id == RegistrationMatch.candidate_vehicle_id)
        .where(RegistrationMatch.owner_id == owner.id)
        .order_by(RegistrationMatch.id)
    )
    if status is not None:
        query = query.where(RegistrationMatch.status == status)
    return [shape(match, candidate) for match, candidate in session.execute(query)]


class BulkDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["different_car"]
    ids: list[int] | None = None
    note: str | None = Field(default=None, max_length=200)


@router.post("/registration-matches/decide")
def decide_many(
    body: BulkDecision,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    owned = {
        match.id: match
        for match in session.scalars(
            select(RegistrationMatch).where(RegistrationMatch.owner_id == owner.id)
        )
    }
    if body.ids is None:
        chosen = [match_id for match_id, match in owned.items() if match.status == "pending"]
    else:
        chosen = list(dict.fromkeys(body.ids))
        if any(match_id not in owned for match_id in chosen):
            not_found()
    decided = []
    skipped = []
    for match_id in sorted(chosen):
        match = owned[match_id]
        if match.status != "pending":
            skipped.append(match_id)
            continue
        match.status = "different_car"
        match.decided_at = datetime.now()
        match.note = body.note
        log_match(session, owner.id, match, "different_car", body.note, now_ist())
        decided.append(match_id)
    session.commit()
    return {"decided": decided, "skipped": skipped}


@router.post("/registration-matches/{match_id}")
def decide(
    match_id: int,
    body: Decision,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    match = session.scalars(
        select(RegistrationMatch).where(
            RegistrationMatch.id == match_id, RegistrationMatch.owner_id == owner.id
        )
    ).first()
    if match is None:
        not_found()
    if match.status != "pending":
        said = match.status.replace("_", " ")
        refuse(
            409,
            f"{item_words(session, 'match', match)} was already decided as {said}; nothing was changed; reload.",
            [item(session, "match", match, f"already decided as {said}")],
            reload=True,
        )
    if body.decision == "same_car":
        taken = session.scalars(
            select(Vehicle).where(
                Vehicle.owner_id == owner.id, Vehicle.registration_key == match.registration_key
            )
        ).first()
        alias = session.scalars(
            select(VehicleAlias).where(
                VehicleAlias.owner_id == owner.id, VehicleAlias.alias_key == match.registration_key
            )
        ).first()
        if taken is not None and taken.id != match.candidate_vehicle_id:
            refuse(
                409,
                f"{item_words(session, 'match', match)} is already another car of this fleet; nothing was changed.",
                [item(session, "match", match, "already another car")],
            )
        if alias is not None and alias.removed_at is not None:
            alias.removed_at = None
            alias.vehicle_id = match.candidate_vehicle_id
            alias.kind = "match"
        elif alias is not None and alias.vehicle_id != match.candidate_vehicle_id:
            refuse(
                409,
                f"{item_words(session, 'match', match)} is already an alias of another car; nothing was changed.",
                [item(session, "match", match, "already an alias of another car")],
            )
        elif alias is None and taken is None:
            session.add(
                VehicleAlias(
                    owner_id=owner.id,
                    vehicle_id=match.candidate_vehicle_id,
                    alias_key=match.registration_key,
                    created_at=datetime.now(),
                )
            )
    match.status = body.decision
    match.decided_at = datetime.now()
    match.note = body.note
    log_match(session, owner.id, match, body.decision, body.note, now_ist())
    session.commit()
    candidate = session.get(Vehicle, match.candidate_vehicle_id)
    return shape(match, candidate)
