from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.action_refusals import item, item_words, not_found, refuse
from app.auth import current_owner
from app.db import get_session
from app.models import GpsTrip, Owner, TripResult, TripReview
from app.notes import require_note
from app.services import decisions
from app.services.rebuild import rebuild
from app.timeutil import now_ist

router = APIRouter()


class TripReviewBody(BaseModel):
    status: Literal["confirmed", "excluded"]
    note: str | None = None

    @model_validator(mode="after")
    def excluded_needs_a_note(self):
        if self.status == "excluded":
            self.note = require_note(self.note or "")
        return self


@router.post("/trips/{trip_id}/review")
def review_trip(
    trip_id: int,
    body: TripReviewBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    trip = session.scalars(
        select(GpsTrip).where(GpsTrip.id == trip_id, GpsTrip.owner_id == owner.id)
    ).first()
    if trip is None:
        not_found()
    review = session.scalars(select(TripReview).where(TripReview.gps_trip_id == trip.id)).first()
    result = session.scalars(select(TripResult).where(TripResult.gps_trip_id == trip.id)).first()
    if review is None and (result is None or result.state != "undecided"):
        state = "it is not held for review"
        refuse(
            409,
            f"{item_words(session, 'trip', trip)} is not held for review; nothing was changed; reload.",
            [item(session, "trip", trip, state)],
            reload=True,
        )
    now = now_ist()
    if review is None:
        review = TripReview(owner_id=owner.id, vehicle_id=trip.vehicle_id, gps_trip_id=trip.id)
        session.add(review)
    review.status = body.status
    review.note = body.note
    review.decided_at = now
    decisions.record(
        session,
        owner.id,
        trip.vehicle_id,
        "trip_review",
        ("trip", trip.id, trip.started_at.date()),
        body.status,
        body.note,
        decisions.trip_effect(session, owner.id, trip, result),
        body.status == "excluded",
        now,
    )
    session.commit()
    rebuild(session, owner.id, {trip.vehicle_id}, None, now, "data_changed")
    result = session.scalars(select(TripResult).where(TripResult.gps_trip_id == trip.id)).first()
    return {
        "trip_id": trip.id,
        "status": review.status,
        "state": result.state if result is not None else review.status,
        "decided_at": review.decided_at.isoformat(),
    }
