from datetime import timedelta
from types import SimpleNamespace


def _copy(event, occurred_at):
    if hasattr(event, "__table__"):
        values = {c.name: getattr(event, c.name) for c in event.__table__.columns}
    else:
        values = dict(vars(event))
    values["occurred_at"] = occurred_at
    return SimpleNamespace(**values)


def _overlap(began, ended, trip):
    return min(ended, trip.ended_at) - max(began, trip.started_at)


def check_fill_times(events, trips, reviews, settings):
    margin = timedelta(minutes=settings.fill_trip_margin_min)
    decided = {r.energy_event_id: r for r in reviews}
    ordered = sorted(trips, key=lambda t: (t.started_at, t.ended_at))
    used = []
    fields = {}
    for event in events:
        if getattr(event, "time_stated", True) is False:
            fields[event.id] = {
                "time_note": False,
                "time_state": None,
                "time_used_at": None,
                "time_trip_started_at": None,
                "time_trip_ended_at": None,
                "time_trip_source": None,
            }
            used.append(event)
            continue
        review = decided.get(event.id)
        corrected = (
            review is not None and review.status == "corrected" and review.corrected_at is not None
        )
        moment = review.corrected_at if corrected else event.occurred_at
        began = getattr(event, "session_started_at", None)
        if began is not None and not corrected:
            trip = next((t for t in ordered if _overlap(began, moment, t) > margin), None)
        else:
            trip = next(
                (t for t in ordered if t.started_at + margin < moment < t.ended_at - margin), None
            )
        if trip is not None:
            state = "confirmed" if review is not None and review.status == "confirmed" else "noted"
        elif review is None:
            state = None
        else:
            state = "corrected" if corrected else review.status
        fields[event.id] = {
            "time_note": trip is not None,
            "time_state": state,
            "time_used_at": moment if corrected else None,
            "time_trip_started_at": trip.started_at if trip is not None else None,
            "time_trip_ended_at": trip.ended_at if trip is not None else None,
            "time_trip_source": trip.source if trip is not None else None,
        }
        used.append(_copy(event, moment) if corrected else event)
    return used, fields
