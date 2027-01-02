from app.engine.figures import against, shown

ASSUMED_FULL_REASON = "full fill assumed, not stated"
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


def source_unit_text(per_car, cars, source, percent, days, gps_km, odo_km, label):
    if per_car:
        head = f"This car on {source} reads"
    else:
        head = f"All {cars} cars on {source} read"
    text = (
        f"{head} about {shown(percent, 'percent')} percent of the odometer over {days} days "
        f"({gps_km} km of GPS against {odo_km} km). That is close to a {label} conversion, "
        f"so the source may report {label}. Nothing was converted; check the unit of the source."
    )
    if per_car:
        text += " A single car can also have a real gap."
    return text


def source_unit_flag_line(source_unit):
    if source_unit["per_car"]:
        return (
            f"This car alone reads about {shown(source_unit['percent'], 'percent')} percent of the odometer; "
            "a single car can also have a real gap. "
        )
    return source_unit["text"] + " "


def _cause(f):
    if not f.get("heartbeat", True) and f.get("gps_shortfall_days", 0) >= 1:
        return CAUSE_UNKNOWN_TEXT
    return ""


def _percent(value):
    return shown(value, "percent")


def _lapsed(f):
    text = f" The confirmed steady difference of {_percent(f['steady_ratio_applied_pct'])} percent no longer applies"
    if f.get("steady_ratio_ignored_km_week") is not None:
        text += f"; it was taking off about {km(f['steady_ratio_ignored_km_week'])} km a week"
    text += "."
    if f.get("steady_ratio_review") == "outside_band":
        text += (
            " The car's own pattern has moved away from it; confirm the new figure or remove the old one."
        )
    else:
        text += " Its review is overdue; review it or confirm it again to apply it."
    return text


def _steady(f):
    if f.get("steady_ratio_applied_pct") is not None:
        if f.get("steady_ratio_lapsed"):
            return _lapsed(f)
        text = (
            " Judged after taking off the car's confirmed steady difference of "
            f"{_percent(f['steady_ratio_applied_pct'])} percent."
        )
        if f.get("steady_ratio_ignored_km_week") is not None:
            text += f" This takes off about {km(f['steady_ratio_ignored_km_week'])} km a week."
        if f.get("steady_ratio_review") == "due":
            text += (
                f" The confirmed ratio is due for review and stops applying on "
                f"{f['steady_ratio_lapses_on']}."
            )
        return text
    if f.get("steady_ratio_proposed_pct") is not None:
        text = (
            f" This car's GPS has been about {_percent(f['steady_ratio_proposed_pct'])} percent "
            f"below its odometer for {f['steady_ratio_days']} days. If that is normal for this "
            "car, confirm it and the car will be judged against it."
        )
        if f.get("steady_ratio_proposed_ignored_km_week") is not None:
            text += (
                f" Confirming it would take off about "
                f"{km(f['steady_ratio_proposed_ignored_km_week'])} km a week."
            )
        return text
    return ""


def km(value):
    return shown(value, "km")


def qty(value, unit):
    return shown(value, unit)


LOW_STATE_LABEL = "less energy than expected"
LOW_CAUSES = (
    "fills missing from the records (a cash fill, a card file not loaded), energy bought outside the fleet, "
    "an odometer that reads low, or a car more efficient than its baseline"
)


def time_not_stated_label(sources):
    return f"less certain: fill time not stated ({', '.join(sources)})"


def low_window_text(unit, used, expected, distance, opened, closed, gap_pct):
    percent = shown(abs(gap_pct) * 100, "percent")
    return (
        f"Used {qty(used, unit)} {unit} against {qty(expected, unit)} {unit} expected over {km(distance)} km "
        f"between {opened} and {closed}, {percent} percent less. This is not a gap and is not counted "
        f"toward a flag. Possible causes, none of them assumed: {LOW_CAUSES}. "
        "It is not used for this car's own efficiency."
    )


def _used_span(f):
    if f.get("used_days_covered") is None:
        return ""
    return f" Over {f['used_days_covered']} used days between {f['first_day']} and {f['last_day']}."


def _promoted(f):
    if f.get("tier") != "flag" or not f.get("promotion_reason"):
        return ""
    if f["promotion_reason"] == "persisted":
        return f" Raised from a watch after {f['promotion_days']} days."
    return " Raised from a watch because the gap grew."


def _over(f):
    if f.get("used_days_covered") is None:
        return f"over {f['watch_days']} days"
    return f"over {f['used_days_covered']} used days between {f['first_day']} and {f['last_day']}"


def _watch(f):
    if f.get("episode_pause"):
        paused = ""
        if f.get("paused_days"):
            paused = f" {f['paused_days']} days that could not be judged are not counted."
        return (
            f"Small gap building up, not yet a flag: {km(f['unexplained_km'])} km unexplained over "
            f"{f['watch_days']} days building, though no {f['persistence_days']} days in a row."
            + paused
            + f" It becomes a flag after {f['watch_promote_days']} judged days or if it grows."
            + _cause(f)
            + _steady(f)
        )
    return (
        f"Small gap building up, not yet a flag: {km(f['unexplained_km'])} km of unexplained "
        f"distance {_over(f)}, though no {f['persistence_days']} days in a row. "
        f"It becomes a flag if it keeps going for {f['watch_promote_days']} days or grows."
        + _cause(f)
        + _steady(f)
    )


def _persistent(f):
    return (
        f"{f['units']} days in a row where the odometer showed more distance than the GPS trips, "
        f"{km(f['unexplained_km'])} km in total. Days with no data or problems were not counted."
        + _used_span(f)
        + _cause(f)
        + _steady(f)
    )


def _slow_surplus(f):
    return (
        f"A small surplus on most of the last {f['window_days']} days adds up to "
        f"{km(f['unexplained_km'])} km, though no single day was large."
        + _used_span(f)
        + _cause(f)
        + _steady(f)
        + _promoted(f)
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
        if f.get("step_continues"):
            parts.append(
                "The readings continue from the lower figure; it may be a replaced instrument. "
                "See Odometer steps."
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
        f"Used {qty(f['used_qty'], f['unit'])} {f['unit']} against {qty(f['expected_qty'], f['unit'])} {f['unit']} "
        f"expected in {f['windows']} windows in a row, {qty(f['gap_qty'], f['unit'])} {f['unit']} more."
    )
    if f.get("lowest_gap_pct") is not None:
        text += f" The smallest gap in these windows was {against(f['lowest_gap_pct'], f['tol_pct'], 'percent')}."
    if f.get("measure_point") in ("wall", "battery"):
        text += f" Measured at the {f['measure_point']}."
    if f.get("assumed_windows"):
        text += (
            f" {f['assumed_windows']} of these {f['windows']} windows rest on a full fill "
            "that the file did not state."
        )
    return text


def _energy_without_distance(f):
    if f["fills"] == 1:
        return f"{qty(f['quantity'], f['unit'])} {f['unit']} added with no distance since the previous fill."
    return (
        f"{qty(f['quantity'], f['unit'])} {f['unit']} added over {f['fills']} fills with no distance "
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
            + f"Since the last full fill {qty(f['used_qty'], f['unit'])} {f['unit']} was added against "
            f"{qty(f['expected_qty'], f['unit'])} {f['unit']} expected, {qty(f['gap_qty'], f['unit'])} {f['unit']} more."
        )
    return (
        lead
        + f"{qty(f['used_qty'], f['unit'])} {f['unit']} was added. This estimate cannot show a shortfall: "
        "the tank may still hold the rest. Record a full fill to close the window."
    )


def _energy_event_held(f):
    return (
        f"{qty(f['quantity'], f['unit'])} {f['unit']} is more than the car can hold, "
        f"{qty(f['capacity_qty'], f['unit'])} {f['unit']}; confirm or correct it."
    )


TEMPLATES = {
    "persistent": _persistent,
    "slow_surplus": _slow_surplus,
    "tracker_offline": _tracker_offline,
    "odometer_problem": _odometer_problem,
    "gps_exceeds_odometer": _gps_exceeds,
    "energy_gap": _energy_gap,
    "energy_without_distance": _energy_without_distance,
    "energy_unverifiable": _energy_unverifiable,
    "energy_event_held": _energy_event_held,
}


def _held_odometer(f):
    if "held_days" not in f:
        return ""
    if f.get("usual_day_km") is None:
        return (
            " No usual day is known for this car yet, so its odometer on the held days cannot be "
            "compared."
        )
    if f.get("held_high_days", 0) < 1:
        return ""
    return (
        f" On {f['held_high_days']} of the {f['held_days']} held days the odometer showed at least "
        f"{shown(f['held_odo_multiple'], 'multiple')} times this car's usual {km(f['usual_day_km'])} km a day while "
        "GPS was lost. The cause is unknown."
    )


def _held_building(f):
    if not f.get("building_gap_km"):
        return ""
    return f" A small gap was also building on these days: {km(f['building_gap_km'])} km."


def held_check_text(check):
    if check["usual_day_km"] is None:
        return (
            f"The odometer showed {km(check['odo_km'])} km. No usual day is known for this car yet."
        )
    return (
        f"The odometer showed {km(check['odo_km'])} km, {shown(check['multiple'], 'multiple')} times this car's recent "
        f"usual {km(check['usual_day_km'])} km a day, while GPS was lost. The cause is unknown."
    )


def _money(f):
    if f.get("value_withheld"):
        return " Not estimated: the source may report another unit."
    if f.get("estimated_value") is None:
        return ""
    text = (
        f" Estimate at your recorded price: {shown(f['estimated_value'], 'currency')} {f['currency']} "
        f"({shown(f['value_qty'], f['value_unit'])} {f['value_unit']} at {shown(f['price_per_unit'], 'currency')} {f['currency']} "
        f"per {f['value_unit']}, price from {f['price_from']})."
    )
    if f["value_basis"] == "km_at_car_figure":
        source = {"own": "own history", "confirmed_reference": "this car's confirmed reference"}.get(
            f["value_efficiency_source"], "model figure"
        )
        text += (
            f" Estimated from the car's efficiency: {km(f['value_km'])} km at "
            f"{shown(f['value_efficiency'], 'multiple')} {f['efficiency_unit']} ({source})."
        )
    if f.get("price_basis") == "wall":
        text += " The price is taken as the wall price (charger or meter), not the battery."
    return text


def flag_text(code, facts):
    lead = source_unit_flag_line(facts["source_unit"]) if facts.get("source_unit") else ""
    return lead + _flag_body(code, facts)


def _flag_body(code, facts):
    if facts.get("tier") == "watch":
        text = _watch(facts)
    else:
        text = TEMPLATES[code](facts)
    if facts.get("paid_only"):
        text += PAID_ONLY_TEXT
    if facts.get("held"):
        text += HELD_TEXT + _held_odometer(facts) + _held_building(facts)
    return text + _money(facts)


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


def steady_line(status, confirmed_percent, applying=True, review_state=None):
    if confirmed_percent is None:
        return None
    if not applying:
        line = (
            f"A confirmed steady difference of {_percent(confirmed_percent)} percent between "
            "the odometer and GPS no longer applies and is not taken off this car's days."
        )
        if review_state == "outside_band":
            line += " The car's own pattern has moved away from it; confirm the new figure or remove the old one."
        else:
            line += " Its review is overdue; review it or confirm it again to apply it."
        return line
    line = (
        f"A confirmed steady difference of {_percent(confirmed_percent)} percent between "
        "the odometer and GPS is taken off this car's days."
    )
    return line


def mixed_label(parts):
    wall = parts["wall_qty"] + parts["unspecified_qty"]
    return (
        f"wall and battery energy in one window: {shown(wall, 'kWh')} kWh at the wall, "
        f"{shown(parts['battery_qty'], 'kWh')} kWh at the battery; the wall part is read at "
        f"{shown(parts['loss_share'] * 100, 'percent')} percent loss and that loss is counted as uncertain "
        f"({shown(parts['loss_qty'], 'kWh')} kWh)."
    )


def baseline_text(check):
    text = (
        "This car has covered about "
        f"{shown(check['worse_share'] * 100, 'percent')} percent less distance on the same energy than the model figure "
        f"({shown(check['own_efficiency'], 'multiple')} against {shown(check['model_efficiency'], 'multiple')} {check['efficiency_unit']})."
    )
    if check.get("measure_point") in ("wall", "battery"):
        text += f" Measured at the {check['measure_point']}."
    if check["state"] == "confirmed" and check.get("confirmed_at"):
        text += f" This was confirmed by the owner on {check['confirmed_at']}."
    return text


EV_LEVELS_MISSING = "EV windows are less certain than fuel windows because charge levels are not recorded"
HELD_LABEL = "GPS missing or very low"
SETTLING_LABEL = "data may still arrive"
UNCHECKED = "unchecked"


_km = km


def reading_held_text(row):
    return (
        f"This odometer reading ({_km(row['reading_km'])} km on {row['recorded_at']}) looks wrong. "
        f"The readings before ({_km(row['previous_km'])} km) and after ({_km(row['next_km'])} km) agree "
        f"with the GPS trips ({_km(row['previous_gps_km'])} km and {_km(row['next_gps_km'])} km between "
        "them and this reading), so it was left out. Confirm it or enter the right figure."
    )


def trip_meter_reading_text(row):
    return (
        f"This odometer reading ({_km(row['reading_km'])} km on {row['recorded_at']}) looks like a trip "
        f"meter: the odometer is near {_km(row['level_km'])} km. It was left out of the odometer series and "
        "nothing was changed. Enter the right figure, or keep it as typed, in which case the day will show "
        "the odometer going backwards."
    )


def trip_meter_text(row):
    count = row["count"]
    noun = "reading looks" if count == 1 else "readings look"
    return (
        f"{row['registration']}: {count} {noun} like a trip meter (figures {_km(row['low_km'])} to "
        f"{_km(row['high_km'])} km against an odometer near {_km(row['level_km'])} km) on "
        f"{', '.join(row['dates'])}. They are held out of the odometer series; nothing was changed."
    )


def fill_inside_trip_text(row):
    if row.get("session_started_at") is not None:
        return (
            f"The charge ran from {row['session_started_at']} to {row['occurred_at']}, and charging overlaps a "
            f"trip ({row['trip_started_at']} to {row['trip_ended_at']}). "
            "Check the times. This is a note about the data, not a flag."
        )
    if row.get("unit") == "kWh":
        meaning = row.get("time_meaning")
        if meaning in ("start", "end"):
            lead = f"The {meaning} time of this charge, {row['occurred_at']}, falls inside a trip"
        else:
            lead = (
                f"A charge was recorded at {row['occurred_at']} while the car's trips show it moving; "
                "charge time meaning not stated"
            )
        return (
            f"{lead} ({row['trip_started_at']} to {row['trip_ended_at']}). Check the time. "
            "The charge may have been timed by a different clock from the trips."
        )
    return (
        f"A fill was recorded at {row['occurred_at']} while the car's trips show it moving "
        f"({row['trip_started_at']} to {row['trip_ended_at']}). Check the time. "
        "The fill may have been timed by a different clock from the trips."
    )


def standby_note_text(row):
    return (
        f"{row['event_count']} small fills or charges ({qty(row['quantity'], row['unit'])} {row['unit']} in all) with "
        f"no distance between {row['first_day']} and {row['last_day']}. That is "
        f"{against(row['quantity'], row['minimum'], row['unit'])}, so this is a note, not a flag. Parked use such as air conditioning, "
        "preconditioning or standby gives energy like this."
    )


def _holds_text(row):
    if not row["held_days"]:
        return ""
    if row["held_days"] == 1:
        return f" It holds {row['held_from']}."
    return (
        f" It holds {row['held_from']} to {row['held_to']}, {row['held_days']} days, because the odometer "
        "figure that contains the trip covers them."
    )


def implausible_trip_text(row):
    return (
        f"A trip of {km(row['distance_km'])} km from {row['started_at']} to {row['ended_at']} is "
        f"{against(row['speed_kmh'], row['limit_kmh'], 'kmh')}. The days it touches are not judged until you keep it "
        "or leave it out."
    ) + _holds_text(row)


FILL_HELD_REASONS = {
    "over_capacity": "it is more than the car can hold",
    "cluster_over_capacity": "fills close together in time add up to more than the car can hold",
    "far_above_own_fills": "it is far above the car's own fills",
}


def fill_held_text(row):
    other = row.get("duplicate_of")
    if row["reason"] == "possible_duplicate" and other:
        return (
            f"A fill of {qty(row['quantity'], row['unit'])} {row['unit']} on {row['occurred_at']} from {row['source']} "
            f"may be the same fill as {qty(other['quantity'], other['unit'])} {other['unit']} on {other['occurred_at']} "
            f"from {other['source']}, so it is held out of the energy check. Keep both or leave this one out."
        )
    far = row.get("far")
    if far is not None and row.get("corrected_quantity") is None:
        return (
            f"A fill of {qty(row['quantity'], far['unit'])} {far['unit']} on {row['occurred_at']} is held out of the "
            f"energy check because it is {shown(far['multiple'], 'multiple')} times the largest earlier fill of this car "
            f"({qty(far['reference_qty'], far['unit'])} {far['unit']}, of {far['earlier_fills']} earlier fills) and no "
            "capacity is recorded. Keep it as entered if it is right, or enter the right quantity. If you "
            f"know the tank size, record it as the car's capacity; it is at least "
            f"{qty(far['capacity_at_least_qty'], far['unit'])} {far['unit']}. Nothing is recorded for you."
        )
    reason = FILL_HELD_REASONS.get(row["reason"], "it cannot be right")
    capacity = ""
    if row["capacity_qty"] is not None:
        capacity = f" ({qty(row['capacity_qty'], row['unit'])} {row['unit']})"
    corrected = row.get("corrected_quantity")
    if corrected is not None:
        return (
            f"A fill of {qty(row['uploaded_quantity'], row['unit'])} {row['unit']} on {row['occurred_at']} was "
            f"uploaded; you corrected it to {qty(corrected, row['unit'])} {row['unit']}, which is still more than "
            f"the car can hold{capacity}. Keep the uploaded figure, or enter the right quantity."
        )
    return (
        f"A fill of {qty(row['quantity'], row['unit'])} {row['unit']} on {row['occurred_at']} is held out of the "
        f"energy check because {reason}{capacity}. Keep it as entered or enter the right quantity."
    )


def registration_match_text(row):
    return (
        f"{row['rows_held']} rows for {row['incoming_registration']} were not loaded because it is "
        f"one edit from {row['candidate_registration']}. Say whether it is the same car or a "
        "different car, then upload the file again."
    )


WITHDRAWN_REASONS = {
    "car_facts_changed": "a fact about the car was edited",
    "settings_changed": "a setting was changed",
    "odometer_step_recorded": "an odometer step was recorded as a reset",
    "odometer_step_removed": "a recorded odometer reset was removed",
}


def withdrawn_reason_text(reason):
    if reason is None:
        return None
    return WITHDRAWN_REASONS.get(reason, reason)
