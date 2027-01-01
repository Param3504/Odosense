from fastapi import HTTPException

from app.engine.figures import exact, shown
from app.models import EnergyEvent, GpsTrip, OdometerReading, Vehicle

NOT_FOUND = "That item is no longer there; reload."
NOTHING_CHANGED = "Nothing was changed."


def refuse(status, sentence, items=(), reload=False, others=None):
    detail = {"sentence": sentence, "nothing_changed": True, "reload": reload, "items": list(items)}
    if others is not None:
        detail["others"] = others
    raise HTTPException(status_code=status, detail=detail)


def not_found():
    refuse(404, NOT_FOUND, reload=True)


def failed(sentence):
    refuse(500, sentence)


def car_of(session, vehicle_id):
    vehicle = session.get(Vehicle, vehicle_id) if vehicle_id is not None else None
    return vehicle.registration if vehicle is not None else ""


def _subject(session, row):
    model = {"trip": GpsTrip, "fill": EnergyEvent, "reading": OdometerReading}[row.kind]
    return session.get(model, row.subject_id)


def item_parts(session, kind, row):
    if kind == "conflict":
        subject = _subject(session, row)
        if subject is None:
            return {"car": car_of(session, row.vehicle_id), "date": None, "figure_shown": None}, kind
        return item_parts(session, row.kind, subject)
    car = car_of(session, getattr(row, "vehicle_id", None))
    if kind == "trip":
        return {"car": car, "date": row.started_at.date().isoformat(), "figure_shown": f"{shown(row.distance_km, 'km')} km"}, kind
    if kind == "fill":
        return {
            "car": car,
            "date": row.occurred_at.date().isoformat(),
            "figure_shown": f"{shown(row.quantity, row.unit)} {row.unit}",
        }, kind
    if kind == "reading":
        return {"car": car, "date": row.recorded_at.date().isoformat(), "figure_shown": f"{exact(row.reading_km)} km"}, kind
    if kind == "flag":
        return {
            "car": car,
            "date": row.last_as_of.isoformat(),
            "figure_shown": row.kind.replace("_", " "),
            "first": row.first_as_of.isoformat(),
        }, kind
    if kind == "plate":
        return {"car": "", "date": row.last_seen_at.date().isoformat(), "figure_shown": row.plate}, kind
    if kind == "match":
        return {"car": car_of(session, row.candidate_vehicle_id), "date": None, "figure_shown": row.raw_registration}, kind
    return {"car": car, "date": None, "figure_shown": None}, kind


def item_words(session, kind, row):
    parts, base = item_parts(session, kind, row)
    car, date, figure = parts["car"], parts["date"], parts["figure_shown"]
    on = f" on {date}" if date else ""
    if base == "trip":
        return f"the {figure} trip of {car}{on}"
    if base == "fill":
        return f"the {figure} fill of {car}{on}"
    if base == "reading":
        return f"the odometer reading of {figure} of {car}{on}"
    if base == "flag":
        return f"the {figure} flag of {car} from {parts['first']} to {date}"
    if base == "plate":
        return f"the plate {figure}"
    if base == "match":
        return f"the registration {figure}, which looks like {car}"
    if base == "conflict":
        return f"the uploaded figure of {car}{on}"
    return "that item"


def item(session, kind, row, why):
    parts, _ = item_parts(session, kind, row)
    return {
        "kind": kind,
        "id": row.id,
        "car": parts["car"],
        "date": parts["date"],
        "figure_shown": parts["figure_shown"],
        "why": why,
    }


def _field_words(location):
    names = [str(part) for part in location if part not in ("body", "query", "path")]
    return " ".join(names).replace("_", " ") if names else "request"


def _reason(message):
    text = message.removeprefix("Value error, ").strip()
    return text[:1].lower() + text[1:] if text[:1].isupper() and not text[:2].isupper() else text


def validation_detail(errors):
    parts = [f"The {_field_words(e.get('loc', ()))} was not accepted: {_reason(str(e.get('msg', '')))}" for e in errors]
    return {
        "sentence": "; ".join(parts) + "; nothing was changed.",
        "nothing_changed": True,
        "reload": False,
        "items": [],
    }
