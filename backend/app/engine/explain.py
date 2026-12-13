PAID_ONLY_TEXT = (
    " The gap includes empty running; the baseline is learned per car and never shared."
)
HELD_TEXT = (
    " Held back by a fleet notice: GPS was missing or very low on the same days on most of your"
    " cars; check this car when the notice ends."
)
NOTE_TEXT = (
    "all your cars show this today; likely a data issue. "
    "GPS is missing or very low on these cars."
)
CAUSE_UNKNOWN_TEXT = (
    " The cause is unknown: the tracker may have lost signal or been unplugged, or the car may "
    "have made trips that were not recorded. Connecting a tracker heartbeat feed would tell "
    "these apart."
)


def _cause(f):
    if not f.get("heartbeat", True) and f.get("gps_shortfall_days", 0) >= 1:
        return CAUSE_UNKNOWN_TEXT
    return ""


def _percent(value):
    return f"{value:g}"


def _steady(f):
    if f.get("steady_ratio_applied_pct") is not None:
        return (
            " Judged after taking off the car's confirmed steady difference of "
            f"{_percent(f['steady_ratio_applied_pct'])} percent."
        )
    if f.get("steady_ratio_proposed_pct") is not None:
        return (
            f" This car's GPS has been about {_percent(f['steady_ratio_proposed_pct'])} percent "
            f"below its odometer for {f['steady_ratio_days']} days. If that is normal for this "
            "car, confirm it and the car will be judged against it."
        )
    return ""


def km(value):
    return f"{value:.1f}"


def qty(value):
    return f"{value:.2f}"


def _persistent(f):
    return (
        f"{f['units']} days in a row where the odometer showed more distance than the GPS trips, "
        f"{km(f['unexplained_km'])} km in total. Days with no data or problems were not counted."
        + _cause(f)
        + _steady(f)
    )


def _repeating(f):
    return (
        f"Repeating pattern: {f['gap_units']} of the last {f['window_days']} days had unexplained "
        f"distance, though never {f['persistence_days']} days in a row. "
        f"{km(f['unexplained_km'])} km in total across the flagged days."
        + _cause(f)
        + _steady(f)
    )


def _slow_surplus(f):
    return (
        f"A small surplus on most of the last {f['window_days']} days adds up to "
        f"{km(f['unexplained_km'])} km, though no single day was large."
        + _cause(f)
        + _steady(f)
    )


def _tracker_offline(f):
    return (
        f"The tracker was not seen on {f['days']} days while the odometer kept rising, "
        f"{km(f['unexplained_km'])} km unexplained."
    )


def _odometer_problem(f):
    parts = []
    if f["backward_days"]:
        parts.append(
            f"The odometer reading went backward on {f['backward_days']} days, so no distance "
            "could be worked out. Check for a mistyped reading or a replaced odometer."
        )
    if f["stalled_days"]:
        parts.append(
            f"The odometer did not move on {f['stalled_days']} days while GPS showed the car moving."
        )
    return " ".join(parts)


def _gps_exceeds(f):
    return (
        f"GPS showed {km(f['surplus_km'])} km more than the odometer on {f['days']} days; "
        "the tracker or the odometer may be off."
    )


def _energy_gap(f):
    text = (
        f"Used {qty(f['used_qty'])} {f['unit']} against {qty(f['expected_qty'])} {f['unit']} "
        f"expected in {f['windows']} windows in a row, {qty(f['gap_qty'])} {f['unit']} more."
    )
    if f.get("measure_point") in ("wall", "battery"):
        text += f" Measured at the {f['measure_point']}."
    return text


def _energy_without_distance(f):
    if f["fills"] == 1:
        return f"{qty(f['quantity'])} {f['unit']} added with no distance since the previous fill."
    return (
        f"{qty(f['quantity'])} {f['unit']} added over {f['fills']} fills with no distance "
        "since the previous fill."
    )


def _energy_unverifiable(f):
    lead = "Estimate only: "
    if f["no_full_fill"]:
        lead += "no full fill has been recorded for this car. "
    else:
        lead += f"no full fill has closed this window for {f['days_open']} days. "
    if f["estimate_suspect"] and f["gap_qty"] is not None:
        return (
            lead
            + f"Since the last full fill {qty(f['used_qty'])} {f['unit']} was added against "
            f"{qty(f['expected_qty'])} {f['unit']} expected, {qty(f['gap_qty'])} {f['unit']} more."
        )
    return (
        lead
        + f"{qty(f['used_qty'])} {f['unit']} was added. This estimate cannot show a shortfall: "
        "the tank may still hold the rest. Record a full fill to close the window."
    )


def _energy_event_held(f):
    return (
        f"{qty(f['quantity'])} {f['unit']} is more than the car can hold, "
        f"{qty(f['capacity_qty'])} {f['unit']}; confirm or correct it."
    )


TEMPLATES = {
    "persistent": _persistent,
    "repeating": _repeating,
    "slow_surplus": _slow_surplus,
    "tracker_offline": _tracker_offline,
    "odometer_problem": _odometer_problem,
    "gps_exceeds_odometer": _gps_exceeds,
    "energy_gap": _energy_gap,
    "energy_without_distance": _energy_without_distance,
    "energy_unverifiable": _energy_unverifiable,
    "energy_event_held": _energy_event_held,
}


def flag_text(code, facts):
    text = TEMPLATES[code](facts)
    if facts.get("paid_only"):
        text += PAID_ONLY_TEXT
    if facts.get("held"):
        text += HELD_TEXT
    return text


def notice_text(kind, affected, assessed, run_days, standing, ended):
    if kind == "note":
        return NOTE_TEXT
    text = (
        f"GPS missing or very low on {affected} of {assessed} cars. "
        "Those cars are held back and not judged on this day."
    )
    if standing:
        text += (
            f" This has lasted {run_days} days; held cars are not being judged "
            "until it ends."
        )
    if ended:
        text += f" The notice ended after {run_days} days."
    return text


def steady_line(status, confirmed_percent):
    if confirmed_percent is None:
        return None
    line = (
        f"A confirmed steady difference of {_percent(confirmed_percent)} percent between "
        "the odometer and GPS is taken off this car's days."
    )
    if status == "changed":
        line += " The car's own pattern has since moved away from it; confirm again or remove it."
    return line


HELD_LABEL = "GPS missing or very low"
SETTLING_LABEL = "data may still arrive"
UNCHECKED = "unchecked"
