import statistics
from datetime import timedelta


def _lost_gps(row, settings):
    if row["problem"] == "tracker_offline":
        return True
    if row["problem"] == "gps_shortfall":
        odo = row["odo_km"]
        return bool(odo) and row["gps_km"] <= settings.gps_lost_share * odo + 1e-9
    return False


def _qualifies(row, settings, cutoff):
    return (
        row["interval_index"] is None
        and row["coverage"] == "all_movement"
        and row["counts_for_persistence"]
        and row["odo_km"] is not None
        and row["unexplained_km"] is not None
        and row["odo_km"] >= 4 * settings.tol_abs_km
        and row["day"] <= cutoff
        and not _lost_gps(row, settings)
    )


def propose_ratio(rows, settings, latest_day):
    result = {"status": "insufficient", "proposed_ratio": None, "days_used": 0, "stable_share": None}
    if latest_day is None:
        return result
    cutoff = latest_day - timedelta(days=int(settings.baseline_lag_days))
    ratios = [
        row["unexplained_km"] / row["odo_km"] for row in rows if _qualifies(row, settings, cutoff)
    ]
    result["days_used"] = len(ratios)
    if len(ratios) < settings.steady_ratio_days:
        return result
    median = statistics.median(ratios)
    if median < settings.steady_ratio_min:
        result["status"] = "none"
        return result
    if median > settings.steady_ratio_max:
        result["status"] = "out_of_range"
        return result
    stable = sum(1 for r in ratios if abs(r - median) <= settings.steady_ratio_band + 1e-9)
    share = stable / len(ratios)
    result["stable_share"] = round(share, 4)
    if share < settings.steady_ratio_stable:
        result["status"] = "unstable"
        return result
    result["status"] = "proposed"
    result["proposed_ratio"] = round(median, 4)
    return result


def _mean_odo(rows, settings, latest_day):
    if latest_day is None:
        return None
    start = latest_day - timedelta(days=int(settings.ratio_ignore_days))
    values = [
        row["odo_km"]
        for row in rows
        if row["interval_index"] is None
        and row["state"] != "no_data"
        and row["odo_km"] is not None
        and start < row["day"] <= latest_day
    ]
    return sum(values) / len(values) if values else None


def ignored_km_week(ratio, rows, settings, latest_day):
    if ratio is None:
        return None
    mean = _mean_odo(rows, settings, latest_day)
    if mean is None:
        return None
    return round(ratio * mean * 7, 1)


LAPSE_STATES = {"review_overdue": "overdue", "outside_band": "outside_band"}


def review_state(status, confirmed_at, reviewed_at, settings, now, lapse_reason=None):
    if confirmed_at is None:
        return "none", False, None
    if lapse_reason in LAPSE_STATES:
        return LAPSE_STATES[lapse_reason], False, None
    if status == "changed":
        return "outside_band", False, None
    base = max(confirmed_at, reviewed_at) if reviewed_at is not None else confirmed_at
    review_at = base + timedelta(days=int(settings.ratio_review_days))
    lapse_at = review_at + timedelta(days=int(settings.ratio_grace_days))
    if now < review_at:
        return "ok", True, None
    if now < lapse_at:
        return "due", True, lapse_at.date()
    return "overdue", False, None


def lapse_reason_for(state):
    if state == "overdue":
        return "review_overdue"
    if state == "outside_band":
        return "outside_band"
    return None
