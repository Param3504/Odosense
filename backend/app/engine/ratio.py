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
