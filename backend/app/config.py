from dataclasses import dataclass, fields

from sqlalchemy import select
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class Settings:
    max_vehicles: float = 10
    tol_abs_km: float = 5
    tol_pct: float = 0.10
    persistence_days: float = 3
    window_days: float = 7
    cum_pct: float = 0.05
    cum_min_km: float = 20
    lean_share: float = 0.6
    lean_min_km: float = 1.0
    offline_flag_days: float = 2
    stall_km: float = 0.5
    calibration_days: float = 14
    baseline_lag_days: float = 7
    energy_tol_pct: float = 0.15
    energy_min_litre: float = 2
    energy_min_kg: float = 1.5
    energy_min_kwh: float = 5
    energy_persistence_windows: float = 2
    energy_zero_km: float = 1.0
    own_history_windows: float = 3
    ev_wall_loss: float = 0.12
    fleet_notice_share: float = 0.6
    fleet_notice_min_cars: float = 3
    max_daily_km: float = 1500
    energy_open_days: float = 14
    energy_dup_minutes: float = 30
    energy_net_pct: float = 0.25
    energy_low_pct: float = 0.25
    cum_min_units: float = 6
    episode_close_days: float = 3
    notice_standing_days: float = 7
    checked_growth_pct: float = 0.5
    gps_lost_share: float = 0.2
    settling_days: float = 1
    steady_ratio_days: float = 14
    steady_ratio_min: float = 0.03
    steady_ratio_max: float = 0.20
    steady_ratio_band: float = 0.04
    steady_ratio_stable: float = 0.7
    watch_promote_days: float = 21
    watch_ratio_factor: float = 2
    watch_growth_mult: float = 1.5
    ratio_review_days: float = 60
    ratio_ignore_days: float = 28
    held_odo_multiple: float = 2.0
    usual_day_days: float = 28
    usual_day_min_days: float = 7
    own_worse_pct: float = 0.10
    episode_pause: float = 0
    ratio_grace_days: float = 14
    reg_match_min_len: float = 6
    window_min_km: float = 20
    window_max_round_share: float = 0.05
    round_litre: float = 0.01
    round_kg: float = 0.1
    round_kwh: float = 1.0
    ev_level_tol: float = 5
    stale_days: float = 3
    learning_days: float = 28
    learning_rhythm_days: float = 56
    rhythm_min_uploads: float = 4
    fill_trip_margin_min: float = 10
    standby_min_litre: float = 5
    standby_min_kg: float = 4
    standby_min_kwh: float = 15
    trip_max_speed_kmh: float = 200
    hold_age_days: float = 14
    dup_fill_hours: float = 6
    dup_fill_share: float = 0.05
    fill_far_multiple: float = 3.0
    fill_far_min_fills: float = 5
    resolution_cap_share: float = 0.01
    checked_building_share: float = 0.1
    checked_many_count: float = 3
    checked_many_weeks: float = 12
    trip_meter_low_share: float = 0.5
    trip_meter_min_count: float = 3
    trip_meter_period_days: float = 30
    peer_min_cars: float = 4
    peer_multiple: float = 2.0
    peer_days: float = 28
    upload_reject_share: float = 0.5
    unit_days: float = 28
    unit_min_days: float = 7
    unit_min_cars: float = 3
    unit_band: float = 0.08
    assumed_extra_windows: float = 1
    odometer_silent_days: float = 14
    device_overlap_share: float = 0.5
    device_overlap_min_trips: float = 3
    reject_line_count: float = 5
    reject_line_share: float = 0.05
    used_day_cap_days: float = 21
    min_used_days: float = 3
    low_proposal_windows: float = 4
    starting_review_weeks: float = 12


SETTING_KEYS = tuple(f.name for f in fields(Settings))


SETTING_RANGES = {
    "tol_abs_km": (1, 50, False),
    "tol_pct": (0.02, 0.30, False),
    "persistence_days": (2, 14, True),
    "window_days": (3, 31, True),
    "cum_pct": (0.01, 0.30, False),
    "cum_min_km": (5, 500, False),
    "cum_min_units": (3, 14, True),
    "lean_share": (0.5, 1.0, False),
    "lean_min_km": (0.1, 10, False),
    "offline_flag_days": (1, 14, True),
    "stall_km": (0, 5, False),
    "calibration_days": (7, 60, True),
    "baseline_lag_days": (0, 30, True),
    "energy_tol_pct": (0.05, 0.50, False),
    "energy_min_litre": (0.5, 20, False),
    "energy_min_kg": (0.3, 15, False),
    "energy_min_kwh": (1, 50, False),
    "energy_persistence_windows": (1, 5, True),
    "energy_zero_km": (0, 10, False),
    "own_history_windows": (2, 10, True),
    "ev_wall_loss": (0, 0.30, False),
    "fleet_notice_share": (0.5, 1.0, False),
    "fleet_notice_min_cars": (2, 10, True),
    "max_daily_km": (300, 3000, False),
    "energy_open_days": (7, 90, True),
    "energy_dup_minutes": (0, 240, True),
    "energy_net_pct": (0.05, 0.50, False),
    "energy_low_pct": (0.10, 0.60, False),
    "episode_close_days": (1, 14, True),
    "notice_standing_days": (2, 60, True),
    "checked_growth_pct": (0.1, 2.0, False),
    "gps_lost_share": (0.05, 0.5, False),
    "settling_days": (0, 7, True),
    "steady_ratio_days": (7, 60, True),
    "steady_ratio_min": (0.01, 0.10, False),
    "steady_ratio_max": (0.05, 0.30, False),
    "steady_ratio_band": (0.01, 0.10, False),
    "steady_ratio_stable": (0.5, 1.0, False),
    "watch_promote_days": (7, 90, True),
    "watch_ratio_factor": (1, 4, True),
    "watch_growth_mult": (1.2, 5, False),
    "ratio_review_days": (14, 365, True),
    "ratio_ignore_days": (7, 90, True),
    "held_odo_multiple": (1.2, 10, False),
    "usual_day_days": (7, 90, True),
    "usual_day_min_days": (3, 28, True),
    "own_worse_pct": (0.03, 0.40, False),
    "episode_pause": (0, 1, True),
    "used_day_cap_days": (7, 90, True),
    "min_used_days": (1, 14, True),
    "ratio_grace_days": (0, 90, True),
    "reg_match_min_len": (4, 12, True),
    "window_min_km": (0, 200, False),
    "window_max_round_share": (0.01, 1.0, False),
    "round_litre": (0, 1, False),
    "round_kg": (0, 1, False),
    "round_kwh": (0, 5, False),
    "ev_level_tol": (1, 30, False),
    "stale_days": (1, 60, True),
    "learning_days": (7, 180, True),
    "learning_rhythm_days": (14, 180, True),
    "rhythm_min_uploads": (3, 50, True),
    "fill_trip_margin_min": (0, 120, True),
    "standby_min_litre": (0.5, 50, False),
    "standby_min_kg": (0.3, 40, False),
    "standby_min_kwh": (1, 150, False),
    "trip_max_speed_kmh": (60, 400, True),
    "hold_age_days": (1, 90, True),
    "dup_fill_hours": (1, 48, False),
    "dup_fill_share": (0, 0.5, False),
    "fill_far_multiple": (1.5, 50, False),
    "fill_far_min_fills": (3, 50, True),
    "resolution_cap_share": (0, 0.05, False),
    "checked_building_share": (0, 1, False),
    "checked_many_count": (2, 20, True),
    "checked_many_weeks": (1, 52, True),
    "trip_meter_low_share": (0.05, 0.9, False),
    "trip_meter_min_count": (2, 20, True),
    "trip_meter_period_days": (7, 180, True),
    "peer_min_cars": (3, 10, True),
    "peer_multiple": (1.2, 10, False),
    "peer_days": (14, 90, True),
    "upload_reject_share": (0.1, 1.0, False),
    "unit_days": (7, 90, True),
    "unit_min_days": (3, 28, True),
    "unit_min_cars": (2, 10, True),
    "unit_band": (0.02, 0.25, False),
    "assumed_extra_windows": (0, 3, True),
    "odometer_silent_days": (3, 90, True),
    "device_overlap_share": (0.1, 1.0, False),
    "device_overlap_min_trips": (1, 50, True),
    "reject_line_count": (1, 1000, True),
    "reject_line_share": (0.01, 1.0, False),
    "low_proposal_windows": (3, 12, True),
    "starting_review_weeks": (4, 52, True),
}

READ_ONLY_KEYS = ("max_vehicles",)

CROSS_RULES = (
    ("persistence_days", "window_days", "at most"),
    ("offline_flag_days", "window_days", "at most"),
    ("cum_min_units", "window_days", "at most"),
    ("usual_day_min_days", "usual_day_days", "at most"),
    ("watch_promote_days", "window_days", "at least"),
)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


LOOSENING = {
    **{
        key: "up"
        for key in (
            "tol_abs_km",
            "tol_pct",
            "persistence_days",
            "cum_pct",
            "cum_min_km",
            "cum_min_units",
            "offline_flag_days",
            "calibration_days",
            "baseline_lag_days",
            "energy_tol_pct",
            "energy_min_litre",
            "energy_min_kg",
            "energy_min_kwh",
            "energy_persistence_windows",
            "energy_zero_km",
            "energy_open_days",
            "energy_net_pct",
            "energy_low_pct",
            "ev_wall_loss",
            "gps_lost_share",
            "settling_days",
            "watch_promote_days",
            "watch_ratio_factor",
            "watch_growth_mult",
            "checked_growth_pct",
            "own_worse_pct",
            "stale_days",
            "hold_age_days",
            "window_min_km",
            "window_max_round_share",
            "round_litre",
            "round_kg",
            "round_kwh",
            "ev_level_tol",
            "standby_min_litre",
            "standby_min_kg",
            "standby_min_kwh",
            "resolution_cap_share",
            "peer_min_cars",
            "peer_multiple",
            "episode_pause",
            "assumed_extra_windows",
            "odometer_silent_days",
            "device_overlap_share",
            "device_overlap_min_trips",
            "reject_line_count",
            "reject_line_share",
            "fill_far_multiple",
            "fill_far_min_fills",
        )
    },
    "fleet_notice_share": "down",
    "fleet_notice_min_cars": "down",
    "min_used_days": "down",
}


def loosens(key, before, after) -> bool:
    direction = LOOSENING.get(key)
    if direction is None or before == after:
        return False
    return after > before if direction == "up" else after < before


def _plain(value):
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _range_message(key, low, high, integer, got):
    kind = "a whole number" if integer else "a number"
    return f"{key} must be {kind} from {_plain(low)} to {_plain(high)}, got {_plain(got)}"


def _coerce(key, value):
    low, high, integer = SETTING_RANGES[key]
    if not _is_number(value):
        return None, _range_message(key, low, high, integer, value)
    if integer and float(value) != int(value):
        return None, _range_message(key, low, high, integer, value)
    if value < low or value > high:
        return None, _range_message(key, low, high, integer, value)
    return (int(value) if integer else float(value)), None


def effective_settings(overrides: dict) -> Settings:
    return Settings(**overrides)


def validate_settings(current: dict, changes: dict):
    errors = []
    merged = dict(current)
    for key, value in changes.items():
        if key in READ_ONLY_KEYS:
            errors.append(
                {
                    "key": key,
                    "message": f"{key} is a hard cap and cannot be changed",
                    "min": None,
                    "max": None,
                    "got": value,
                }
            )
            continue
        if key not in SETTING_RANGES:
            errors.append(
                {"key": key, "message": f"{key} is not a setting", "min": None, "max": None, "got": value}
            )
            continue
        if value is None:
            merged.pop(key, None)
            continue
        coerced, message = _coerce(key, value)
        low, high, _ = SETTING_RANGES[key]
        if message:
            errors.append({"key": key, "message": message, "min": low, "max": high, "got": value})
        else:
            merged[key] = coerced
    if not errors:
        effective = effective_settings(merged)
        for first, second, relation in CROSS_RULES:
            a = getattr(effective, first)
            b = getattr(effective, second)
            bad = a > b if relation == "at most" else a < b
            if bad:
                blamed = first if first in changes else second
                if blamed not in changes:
                    continue
                errors.append(
                    {
                        "key": blamed,
                        "message": f"{first} must be {relation} {second} ({_plain(b)}), got {_plain(a)}",
                        "min": SETTING_RANGES[blamed][0],
                        "max": SETTING_RANGES[blamed][1],
                        "got": changes[blamed],
                    }
                )
        if effective.steady_ratio_min >= effective.steady_ratio_max:
            blamed = "steady_ratio_min" if "steady_ratio_min" in changes else "steady_ratio_max"
            if blamed in changes:
                errors.append(
                    {
                        "key": blamed,
                        "message": (
                            f"steady_ratio_min must be less than steady_ratio_max "
                            f"({_plain(effective.steady_ratio_max)}), got {_plain(effective.steady_ratio_min)}"
                        ),
                        "min": SETTING_RANGES[blamed][0],
                        "max": SETTING_RANGES[blamed][1],
                        "got": changes[blamed],
                    }
                )
    return errors, merged


def stored_overrides(session: Session, owner_id: int) -> dict:
    from app.models import OwnerSetting

    result = {}
    for row in session.scalars(select(OwnerSetting).where(OwnerSetting.owner_id == owner_id)):
        if row.key in SETTING_RANGES:
            integer = SETTING_RANGES[row.key][2]
            result[row.key] = int(row.value) if integer else float(row.value)
    return result


def load_settings(session: Session, owner_id: int) -> Settings:
    return effective_settings(stored_overrides(session, owner_id))
