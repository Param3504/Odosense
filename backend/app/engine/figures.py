from decimal import ROUND_HALF_EVEN, Decimal

NOT_JUDGED = "not judged"
FIGURES_NOTE = "Figures are rounded for display; flags and totals use the unrounded figures."

PLACES = {
    "litre": 2,
    "kg": 2,
    "kWh": 2,
    "km": 1,
    "percent": 1,
    "multiple": 1,
    "currency": 2,
    "kmh": 0,
}

LABELS = {"percent": " percent", "km": " km", "multiple": " times", "litre": " litre", "kg": " kg", "kWh": " kWh", "kmh": " km per hour"}


def places_of(unit):
    return PLACES[unit]


def _fixed(value, unit):
    places = PLACES[unit]
    text = format(Decimal(repr(float(value))).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN), "f")
    if text.startswith("-") and not text.strip("-0."):
        return text[1:]
    return text


def exact(value):
    text = format(Decimal(repr(float(value))), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def shown(value, unit):
    if value is None:
        return NOT_JUDGED
    return _fixed(value, unit)


def total_shown(values, unit):
    if any(v is None for v in values):
        return NOT_JUDGED
    return _fixed(sum(values), unit)


def against(figure, limit, unit):
    if figure is None:
        return NOT_JUDGED
    label = LABELS.get(unit, "")
    a, b = _fixed(figure, unit), _fixed(limit, unit)
    if figure == limit:
        return f"{a}{label}, at the {b}{label} limit"
    side = "over" if figure > limit else "under"
    if a == b:
        return f"{a}{label}, just {side} the {b}{label} limit"
    return f"{a}{label}, {side} the {b}{label} limit"


def twin(row, unit, *fields):
    for field in fields:
        row[f"{field}_shown"] = shown(row.get(field), unit)
    return row


ENERGY_UNITS = ("litre", "kg", "kWh")
QUANTITY_KEYS = ("quantity", "held_quantity", "used_qty_so_far", "uploaded_quantity", "corrected_quantity", "unexplained_energy", "minimum")
CURRENCY_KEYS = ("estimated_value", "estimated_value_total", "price_per_unit")
MULTIPLE_KEYS = ("multiple", "held_odo_multiple", "efficiency", "value_efficiency")
PERCENT_KEYS = ("steady_ratio_applied_pct", "ratio_pct", "worse_share_pct")


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _unit_for(key, row, inherited):
    if key == "speed_kmh":
        return "kmh", 1
    if key == "km" or key.endswith("_km") or key.endswith("_km_week"):
        return "km", 1
    if key == "gap_pct":
        return "percent", 100
    if key in PERCENT_KEYS:
        return "percent", 1
    if key in MULTIPLE_KEYS:
        return "multiple", 1
    if key in CURRENCY_KEYS:
        return "currency", 1
    if key.endswith("_qty") or key in QUANTITY_KEYS or key == "value":
        found = row.get("unit") or row.get("energy_unit") or row.get("value_unit") or inherited
        if key == "value" and row.get("currency"):
            return "currency", 1
        if found in ENERGY_UNITS:
            return found, 1
    return None, 1


def add_twins(node, inherited=None):
    if isinstance(node, list):
        for item in node:
            add_twins(item, inherited)
    elif isinstance(node, dict):
        own = node.get("unit") or node.get("energy_unit") or inherited
        if own not in ENERGY_UNITS:
            own = inherited
        for key in list(node):
            value = node[key]
            if key.endswith("_shown"):
                continue
            if value is None or _is_number(value):
                unit, scale = _unit_for(key, node, own)
                if unit is not None:
                    node[f"{key}_shown"] = shown(None if value is None else value * scale, unit)
            elif isinstance(value, (dict, list)):
                add_twins(value, own)
    return node
