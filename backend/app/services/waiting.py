from datetime import date

from sqlalchemy import select

from app.engine.figures import shown
from app.engine.money import price_in_force
from app.models import EnergyPrice
from app.services.conflicts import GROUP_MINIMUM, group_key

ENERGY_UNITS = ("litre", "kg", "kWh")
FIRST_SHOWN = 3
LABELS = {
    "readings_held": "An odometer reading is held",
    "odometer_steps": "An odometer step is waiting",
    "fills_held": "A fill is held",
    "fills_reported_cancelled": "A fill was reported cancelled after it was counted",
    "fill_time": "A fill time falls inside a trip",
    "fill_odometer": "A fill's odometer figure does not fit",
    "registration_matches": "A registration looks like a car you already have",
    "trips_undecided": "A trip is held as implausible",
    "car_type_refused": "A car's fuel type was refused",
    "row_conflicts": "An uploaded row differs from the stored figure",
    "unknown_plates": "A registration is not one of your cars",
    "after_retirement": "Rows arrived after a car was retired",
    "reference_review": "A car's own reference needs a review",
}


def _unjudged(row):
    keeps = row.get("keeps")
    if not isinstance(keeps, dict):
        return None
    if keeps.get("odometer_km") is not None:
        return [{"qty": keeps["odometer_km"], "unit": "km", "qty_shown": shown(keeps["odometer_km"], "km")}]
    if keeps.get("quantity") is not None and keeps.get("unit"):
        return [
            {
                "qty": keeps["quantity"],
                "unit": keeps["unit"],
                "qty_shown": shown(keeps["quantity"], keeps["unit"]),
            }
        ]
    return None


def _prices(session, owner_id):
    return [
        {
            "energy_type": p.energy_type,
            "effective_from": p.effective_from,
            "price_per_unit": p.price_per_unit,
            "currency": p.currency,
            "unit": p.unit,
        }
        for p in session.scalars(select(EnergyPrice).where(EnergyPrice.owner_id == owner_id))
    ]


def _value(row, unjudged, prices):
    if not prices or not unjudged:
        return None
    energy_type = row.get("energy_type")
    when = row.get("occurred_at")
    found = [u for u in unjudged if u["unit"] in ENERGY_UNITS]
    if energy_type is None or when is None or not found:
        return None
    price = price_in_force(prices, energy_type, date.fromisoformat(when[:10]))
    if price is None or price["unit"] != found[0]["unit"]:
        return None
    amount = round(found[0]["qty"] * price["price_per_unit"], 2)
    return {"amount": amount, "currency": price["currency"], "shown": shown(amount, "currency")}


def _single(kind, row, prices):
    unjudged = _unjudged(row)
    return {
        "kind": kind,
        "group": None,
        "members": 1,
        "vehicle_id": row.get("vehicle_id") or row.get("candidate_vehicle_id"),
        "registration": row.get("registration") or row.get("candidate_registration") or "",
        "age_days": row.get("waiting_days"),
        "unjudged": unjudged,
        "value": _value(row, unjudged, prices),
        "text": row.get("text") or LABELS[kind],
    }


def _group(kind, key, rows, text):
    ages = [r["waiting_days"] for r in rows if r.get("waiting_days") is not None]
    cars = {r.get("vehicle_id") or r.get("candidate_vehicle_id") for r in rows}
    registrations = sorted({r.get("registration") or r.get("candidate_registration") or "" for r in rows})
    return {
        "kind": kind,
        "group": key,
        "members": len(rows),
        "vehicle_id": next(iter(cars)) if len(cars) == 1 else None,
        "registration": registrations[0] if len(registrations) == 1 else "",
        "age_days": max(ages) if ages else None,
        "unjudged": None,
        "value": None,
        "text": text,
    }


def _conflict_entries(rows):
    buckets = {}
    for row in rows:
        buckets.setdefault(group_key(row), []).append(row)
    entries = []
    for key, members in buckets.items():
        label = f"conflict:{key[0]}:{key[2]}:{key[3]}:{'-'.join(key[1])}"
        if len(members) >= GROUP_MINIMUM:
            entries.append(
                (
                    label,
                    members,
                    f"{len(members)} uploaded {key[0]}s differ from stored figures in {', '.join(key[1])}; "
                    "one decision covers the group.",
                )
            )
        else:
            entries.extend((None, [m], None) for m in members)
    return entries


def order(session, owner_id, rows_by_kind):
    prices = _prices(session, owner_id)
    ordered = []
    for kind, rows in rows_by_kind:
        if kind == "row_conflicts":
            for label, members, text in _conflict_entries(rows):
                if label is None:
                    ordered.append(_single(kind, members[0], prices))
                else:
                    ordered.append(_group(kind, label, members, text))
        elif kind == "registration_matches" and len(rows) >= 2:
            ordered.append(
                _group(
                    kind,
                    "registration_matches",
                    rows,
                    f"{len(rows)} registrations look like cars you already have; one decision covers them all.",
                )
            )
        else:
            for row in rows:
                ordered.append(_single(kind, row, prices))
    ordered.sort(
        key=lambda e: (
            0 if e["value"] is not None else 1,
            -(e["value"]["amount"] if e["value"] is not None else 0),
            0 if e["age_days"] is not None else 1,
            -(e["age_days"] or 0),
            e["registration"],
        )
    )
    for rank, entry in enumerate(ordered, start=1):
        entry["rank"] = rank
        entry["first"] = rank <= FIRST_SHOWN
    return ordered


def count_text(total, decisions):
    items = "1 item" if total == 1 else f"{total} items"
    deciding = "1 decision" if decisions == 1 else f"{decisions} decisions"
    return f"{items}, {deciding}"
