from datetime import timedelta

from sqlalchemy import select

from app.config import SETTING_KEYS, Settings, _plain, stored_overrides
from app.models import DailyReconciliation, DecisionLog

NOTE = "starting_values_reviewed"
REVIEW_TEXT = "I looked at the starting values and kept them."
LINK = "/settings/preview"

DISTANCE_CORE = (
    "tol_abs_km",
    "tol_pct",
    "window_days",
    "calibration_days",
    "baseline_lag_days",
    "settling_days",
    "episode_close_days",
    "episode_pause",
    "min_used_days",
    "used_day_cap_days",
    "max_daily_km",
    "gps_lost_share",
    "stall_km",
    "resolution_cap_share",
    "steady_ratio_days",
    "steady_ratio_min",
    "steady_ratio_max",
    "steady_ratio_band",
    "steady_ratio_stable",
    "ratio_review_days",
    "ratio_grace_days",
    "ratio_ignore_days",
)
ENERGY_MINIMUMS = ("energy_min_litre", "energy_min_kg", "energy_min_kwh")
ENERGY_CORE = (
    "energy_tol_pct",
    "energy_persistence_windows",
    "own_history_windows",
    "energy_zero_km",
    "energy_net_pct",
    "energy_open_days",
    "ev_wall_loss",
    "ev_level_tol",
    "window_min_km",
    "window_max_round_share",
    "round_litre",
    "round_kg",
    "round_kwh",
    "assumed_extra_windows",
    "reg_match_min_len",
)

DECIDES = {
    "flag:distance_persistent": ("persistence_days", *DISTANCE_CORE),
    "flag:distance_cumulative": (
        "cum_pct",
        "cum_min_km",
        "cum_min_units",
        "lean_share",
        "lean_min_km",
        *DISTANCE_CORE,
    ),
    "flag:tracker_offline": ("offline_flag_days", "window_days", "episode_close_days", "settling_days"),
    "flag:odometer_problem": ("tol_abs_km", "max_daily_km", "episode_close_days"),
    "flag:gps_exceeds_odometer": ("tol_abs_km", "tol_pct", "resolution_cap_share", "episode_close_days"),
    "flag:energy_gap": (*ENERGY_CORE, *ENERGY_MINIMUMS),
    "flag:energy_without_distance": ("energy_zero_km", "standby_min_litre", "standby_min_kg", "standby_min_kwh", *ENERGY_MINIMUMS),
    "flag:energy_unverifiable": ("energy_open_days", "own_history_windows", *ENERGY_MINIMUMS),
    "flag:energy_event_held": (
        "fill_far_multiple",
        "fill_far_min_fills",
        "dup_fill_hours",
        "dup_fill_share",
        "energy_dup_minutes",
        "hold_age_days",
    ),
    "tier:watch": ("watch_promote_days", "watch_ratio_factor", "watch_growth_mult"),
    "window:low": ("energy_low_pct", "low_proposal_windows", *ENERGY_MINIMUMS),
    "note:energy_low": ("energy_low_pct", "low_proposal_windows", *ENERGY_MINIMUMS),
    "note:standby": ("standby_min_litre", "standby_min_kg", "standby_min_kwh"),
    "note:trip_meter": ("trip_meter_low_share", "trip_meter_min_count", "trip_meter_period_days"),
    "note:fleet": ("fleet_notice_share", "fleet_notice_min_cars", "notice_standing_days", "gps_lost_share"),
    "note:held_odometer": ("held_odo_multiple", "usual_day_days", "usual_day_min_days"),
    "note:peer": ("peer_min_cars", "peer_multiple", "peer_days"),
    "note:source_unit": ("unit_days", "unit_min_days", "unit_min_cars", "unit_band"),
    "note:odometer_silent": ("odometer_silent_days",),
    "note:device_overlap": ("device_overlap_share", "device_overlap_min_trips"),
    "note:rejected_rows": ("reject_line_count", "reject_line_share", "upload_reject_share"),
    "note:stale": ("stale_days", "rhythm_min_uploads"),
    "note:learning": ("learning_days", "learning_rhythm_days", "min_used_days", "used_day_cap_days"),
    "note:fill_inside_trip": ("fill_trip_margin_min",),
    "note:checked_building": ("checked_growth_pct", "checked_building_share", "checked_many_count", "checked_many_weeks"),
    "note:baseline": ("own_worse_pct",),
    "note:starting_values": ("starting_review_weeks",),
    "hold:fill": ("hold_age_days", "fill_far_multiple", "fill_far_min_fills", "dup_fill_hours", "dup_fill_share", "energy_dup_minutes"),
    "hold:reading": ("hold_age_days", "tol_abs_km", "max_daily_km"),
    "hold:trip": ("hold_age_days", "trip_max_speed_kmh"),
    "hold:odometer_step": ("hold_age_days", "tol_abs_km", "max_daily_km"),
    "hold:registration_match": ("hold_age_days", "reg_match_min_len"),
    "day:gap": DISTANCE_CORE,
    "day:problem": ("tol_abs_km", "max_daily_km", "stall_km"),
    "day:calibrating": ("calibration_days",),
    "day:interval": ("tol_abs_km", "max_daily_km"),
    "day:energy_pending": ("energy_open_days",),
}

DECIDES_NOTHING = ("max_vehicles",)

DAY_STATES = ("gap", "problem", "calibrating", "interval", "energy_pending")

UNIT_SUFFIXES = (
    ("_km", "km"),
    ("_days", "days"),
    ("_minutes", "minutes"),
    ("_min", "minutes"),
    ("_hours", "hours"),
    ("_weeks", "weeks"),
    ("_litre", "litre"),
    ("_kg", "kg"),
    ("_kwh", "kWh"),
    ("_kmh", "km per hour"),
    ("_pct", "as a fraction"),
    ("_share", "as a fraction"),
    ("_windows", "windows"),
)


def label_of(key: str) -> str:
    return key.replace("_", " ")


def unit_of(key: str) -> str:
    for suffix, unit in UNIT_SUFFIXES:
        if key.endswith(suffix):
            return unit
    return ""


def keys_of(kind: str) -> tuple:
    return DECIDES.get(kind, ())


def starting_keys(session, owner_id) -> set:
    overrides = stored_overrides(session, owner_id)
    return {k for k in SETTING_KEYS if k not in overrides and k not in DECIDES_NOTHING}


def rests_on(kinds, starting: set, settings: Settings) -> list:
    found = []
    seen = set()
    for kind in kinds:
        for key in keys_of(kind):
            if key in starting and key not in seen:
                seen.add(key)
                found.append({"key": key, "setting_value": _plain(getattr(settings, key)), "setting_unit": unit_of(key)})
    return found


def row_kinds(row: dict) -> list:
    kinds = [f"flag:{row['kind']}"]
    if row.get("tier") == "watch":
        kinds.append("tier:watch")
    return kinds


def _size(value) -> int:
    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict):
        for key in ("cars", "items"):
            if isinstance(value.get(key), list):
                return len(value[key])
    return 0


def kind_counts(checks: dict, cars: list, notices: list) -> dict:
    counts = {}
    for car in cars:
        for bucket in ("flags", "held", "watch"):
            for row in car[bucket]:
                for kind in row_kinds(row):
                    counts[kind] = counts.get(kind, 0) + 1
        if not any(car[bucket] for bucket in ("flags", "held", "watch")):
            for state in DAY_STATES:
                n = car["state_counts"].get(state, 0)
                if n:
                    counts[f"day:{state}"] = counts.get(f"day:{state}", 0) + n
    for kind, key in (
        ("window:low", "energy_low"),
        ("note:energy_low", "energy_low"),
        ("note:standby", "standby_notes"),
        ("note:trip_meter", "odometer_trip_meter"),
        ("note:held_odometer", "held_odometer_high"),
        ("note:source_unit", "source_unit"),
        ("note:odometer_silent", "odometer_silent"),
        ("note:device_overlap", "device_overlap"),
        ("note:fill_inside_trip", "fill_inside_trip"),
        ("hold:fill", "fills_held"),
        ("hold:reading", "odometer_readings_held"),
        ("hold:trip", "implausible_trips"),
        ("hold:odometer_step", "odometer_steps"),
        ("hold:registration_match", "registration_matches_held"),
    ):
        value = checks.get(key, [])
        if key == "energy_low":
            value = [r for r in value if r.get("kind") == "energy_low"]
        n = _size(value)
        if n:
            counts[kind] = n
    if notices:
        counts["note:fleet"] = len(notices)
    return counts


def first_data_day(session, owner_id):
    return session.scalar(
        select(DailyReconciliation.day)
        .where(DailyReconciliation.owner_id == owner_id, DailyReconciliation.state != "no_data")
        .order_by(DailyReconciliation.day)
        .limit(1)
    )


def last_review(session, owner_id):
    entries = session.scalars(
        select(DecisionLog)
        .where(
            DecisionLog.owner_id == owner_id,
            DecisionLog.kind.in_((NOTE, "setting_changed")),
            DecisionLog.note.is_not(None),
        )
        .order_by(DecisionLog.decided_at.desc())
    )
    first = next(iter(entries), None)
    return first.decided_at.date() if first is not None else None


def block(session, owner_id, settings, checks, cars, notices, latest, today) -> dict:
    starting = starting_keys(session, owner_id)
    counts = kind_counts(checks, cars, notices)
    per_key = {}
    for kind, n in counts.items():
        for key in keys_of(kind):
            if key in starting:
                entry = per_key.setdefault(key, {"items": 0, "kinds": []})
                entry["items"] += n
                entry["kinds"].append(kind)
    items = []
    for key in SETTING_KEYS:
        if key not in per_key:
            continue
        value = _plain(getattr(settings, key))
        unit = unit_of(key)
        shown = f"{value} {unit}".strip()
        n = per_key[key]["items"]
        items.append(
            {
                "key": key,
                "label": label_of(key),
                "value": value,
                "unit": unit,
                "items": n,
                "kinds": per_key[key]["kinds"],
                "text": (
                    f"{label_of(key)} is {shown}, a starting value, not yet checked on your data. "
                    f"{n} items this week rest on it."
                ),
            }
        )
    first = first_data_day(session, owner_id)
    weeks = ((latest - first).days // 7) if first is not None and latest is not None else 0
    reviewed = last_review(session, owner_id)
    limit = timedelta(weeks=int(settings.starting_review_weeks))
    anchor = reviewed if reviewed is not None else first
    due = anchor is not None and today - anchor > limit
    since = ((today - anchor).days // 7) if anchor is not None else 0
    text = f"starting values not reviewed in {since} weeks" if due else None
    return {
        "items": items,
        "weeks_of_data": weeks,
        "last_reviewed_on": reviewed.isoformat() if reviewed else None,
        "review_due": due,
        "text": text,
        "link": LINK,
    }


def empty_block(session, owner_id, settings, latest, today) -> dict:
    return block(session, owner_id, settings, {}, [], [], latest, today)
