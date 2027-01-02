MEASURED_KINDS = ("energy_gap", "energy_without_distance", "energy_unverifiable")
KM_KINDS = ("distance_persistent", "distance_cumulative", "tracker_offline")


def price_in_force(prices, energy_type, day):
    found = [p for p in prices if p["energy_type"] == energy_type and p["effective_from"] <= day]
    return max(found, key=lambda p: p["effective_from"]) if found else None


def efficiency_for(vehicle, check, settings, reference=None):
    if (
        check is not None
        and check.own_efficiency
        and check.windows_used >= settings.own_history_windows
    ):
        return {"value": check.own_efficiency, "unit": vehicle.efficiency_unit, "source": "own"}
    if reference is not None:
        return {"value": reference.efficiency, "unit": reference.efficiency_unit, "source": "confirmed_reference"}
    if vehicle.baseline_efficiency:
        return {"value": vehicle.baseline_efficiency, "unit": vehicle.efficiency_unit, "source": "model"}
    return None


def estimate(episode, energy_type, price, efficiency, settings):
    if price is None or energy_type == "hybrid":
        return None
    kind = episode["kind"]
    facts = episode["facts"]
    if kind in MEASURED_KINDS:
        quantity = episode.get("unexplained_energy")
        if kind == "energy_unverifiable" and not facts.get("estimate_suspect"):
            return None
        if not quantity or quantity <= 0 or episode.get("energy_unit") != price["unit"]:
            return None
        basis = "measured_energy"
        extra = {}
    elif kind in KM_KINDS:
        km = episode.get("unexplained_km")
        if not km or km <= 0 or efficiency is None or efficiency["value"] <= 0:
            return None
        quantity = km / efficiency["value"]
        if energy_type == "ev":
            quantity *= 1 + settings.ev_wall_loss
        basis = "km_at_car_figure"
        extra = {
            "value_km": round(km, 1),
            "value_efficiency": round(efficiency["value"], 2),
            "efficiency_unit": efficiency["unit"],
            "value_efficiency_source": efficiency["source"],
        }
    else:
        return None
    value = round(quantity * price["price_per_unit"], 2)
    shown = {
        "estimated_value": value,
        "value_basis": basis,
        "currency": price["currency"],
        "price_per_unit": price["price_per_unit"],
        "price_from": price["effective_from"].isoformat(),
        "value_qty": round(quantity, 2),
        "value_unit": price["unit"],
        **extra,
    }
    if energy_type == "ev":
        shown["price_basis"] = "wall"
    return shown
