import statistics
from datetime import timedelta

from app.engine.explain import notice_text

GPS_LOSS = "gps_loss"


def lost_gps(row, settings):
    if row.problem == "tracker_offline":
        return True
    if row.problem == "gps_shortfall":
        odo = row.odo_km
        return bool(odo) and odo > 0 and row.gps_km <= settings.gps_lost_share * odo + 1e-9
    return False


def _usual_pool(rows, settings):
    pool = {}
    for row in rows:
        if (
            row.counts_for_persistence
            and row.odo_km is not None
            and not lost_gps(row, settings)
            and not getattr(row, "settling", False)
        ):
            pool.setdefault(row.vehicle_id, []).append((row.day, row.odo_km))
    return pool


def _car_checks(entry, pool, settings):
    checks = []
    first = entry["run_start"] - timedelta(days=int(settings.usual_day_days))
    for row in sorted(entry["affected"], key=lambda r: r.vehicle_id):
        values = [
            odo for day, odo in pool.get(row.vehicle_id, []) if first <= day < entry["run_start"]
        ]
        usual = None
        multiple = None
        high = None
        if len(values) >= settings.usual_day_min_days and row.odo_km is not None:
            usual = round(statistics.median(values), 1)
            if usual > 0:
                multiple = round(row.odo_km / usual, 2)
                high = row.odo_km >= settings.held_odo_multiple * usual - 1e-9
        checks.append(
            {
                "vehicle_id": row.vehicle_id,
                "day": entry["day"].isoformat(),
                "odo_km": None if row.odo_km is None else round(row.odo_km, 1),
                "usual_day_km": usual if multiple is not None else None,
                "multiple": multiple,
                "high": high,
            }
        )
    return checks


def build_fleet(rows, settings, latest_day):
    pool = _usual_pool(rows, settings)
    by_day = {}
    for row in rows:
        if row.counts_for_persistence:
            by_day.setdefault(row.day, []).append(row)
    entries = []
    for day in sorted(by_day):
        assessed = by_day[day]
        affected = [r for r in assessed if lost_gps(r, settings)]
        count = len(assessed)
        kind = None
        if count >= settings.fleet_notice_min_cars:
            if affected and len(affected) >= settings.fleet_notice_share * count - 1e-9:
                kind = "notice"
        elif count >= 2 and len(affected) == count:
            kind = "note"
        if kind is None:
            continue
        entries.append(
            {
                "day": day,
                "kind": kind,
                "vehicle_ids": sorted(r.vehicle_id for r in affected),
                "cars_affected": len(affected),
                "cars_assessed": count,
                "affected": affected,
            }
        )

    last_by_kind = {}
    for entry in entries:
        previous = last_by_kind.get(entry["kind"])
        if previous is not None and entry["day"] - previous["day"] == timedelta(days=1):
            entry["run_start"] = previous["run_start"]
            entry["run_days"] = previous["run_days"] + 1
        else:
            entry["run_start"] = entry["day"]
            entry["run_days"] = 1
        last_by_kind[entry["kind"]] = entry

    run_end = {}
    for entry in entries:
        run_end[(entry["kind"], entry["run_start"])] = entry["day"]

    notices = []
    holds = {}
    for entry in entries:
        standing = entry["kind"] == "notice" and entry["run_days"] >= settings.notice_standing_days
        last_of_run = run_end[(entry["kind"], entry["run_start"])] == entry["day"]
        ended = last_of_run and latest_day is not None and entry["day"] < latest_day
        notices.append(
            {
                "day": entry["day"],
                "problem": GPS_LOSS,
                "kind": entry["kind"],
                "vehicle_ids": entry["vehicle_ids"],
                "cars_key": ",".join(str(v) for v in entry["vehicle_ids"]),
                "cars_affected": entry["cars_affected"],
                "cars_assessed": entry["cars_assessed"],
                "run_start": entry["run_start"],
                "run_days": entry["run_days"],
                "standing": standing,
                "code": "gps_loss_" + entry["kind"],
                "car_checks": _car_checks(entry, pool, settings) if entry["kind"] == "notice" else [],
                "message": notice_text(
                    entry["kind"],
                    entry["cars_affected"],
                    entry["cars_assessed"],
                    entry["run_days"],
                    standing,
                    ended,
                ),
            }
        )
        if entry["kind"] == "notice":
            for vehicle_id in entry["vehicle_ids"]:
                holds[(vehicle_id, entry["day"])] = GPS_LOSS
    return notices, holds


PEER_COMPARED_STATES = ("ok", "gap", "calibrating")


def peer_text(entry, registration):
    percent = round(entry["ratio"] * 100, 1)
    median = round(entry["peer_median_ratio"] * 100, 1)
    floor = ""
    if entry["floor_ratio"] is not None and entry["floor_ratio"] > entry["peer_median_ratio"]:
        floor = f" (read as {round(entry['floor_ratio'] * 100, 1):g} percent, the usual tolerance)"
    return (
        f"{registration}: over {entry['days']} days from {entry['window_start']} to {entry['window_end']}, "
        f"{round(entry['unexplained_km'], 1):g} km of {round(entry['paid_km'], 1):g} paid km ({percent:g} percent) "
        f"were not explained by trips. The other {entry['peer_count']} paid-only cars are at {median:g} percent "
        f"in the middle{floor}, so this car is {round(entry['multiple'], 1):g} times as high. Cars on different "
        "work (airport, outstation, city) differ for honest reasons; nothing here says why."
    )


def peer_section_text(eligible, peer_min_cars):
    return (
        f"{eligible} paid-only cars have enough days; at least {peer_min_cars} are needed to compare them "
        "with each other. Nothing was compared."
    )


def build_peers(rows, live_ids, settings, latest_day):
    if latest_day is None:
        return []
    days = int(settings.peer_days)
    window_start = latest_day - timedelta(days=days - 1)
    need = days // 2
    by_car = {}
    for row in rows:
        if row.vehicle_id not in live_ids or not (window_start <= row.day <= latest_day):
            continue
        if row.coverage != "paid_only":
            continue
        by_car.setdefault(row.vehicle_id, []).append(row)
    entries = {}
    for vehicle_id, mine in by_car.items():
        compared = [
            r
            for r in mine
            if r.unexplained_km is not None
            and r.problem != "implausible_trip"
            and r.state in PEER_COMPARED_STATES
        ]
        unexplained = sum(r.unexplained_km for r in compared)
        paid = sum(r.gps_km or 0 for r in compared)
        entry = {
            "vehicle_id": vehicle_id,
            "window_start": window_start,
            "window_end": latest_day,
            "days": len(compared),
            "unexplained_km": round(unexplained, 2) if compared else None,
            "paid_km": round(paid, 2) if compared and paid > 0 else None,
            "ratio": None,
            "peer_count": 0,
            "peer_median_ratio": None,
            "floor_ratio": None,
            "multiple": None,
            "state": "no_paid_km",
        }
        if paid > 0 and len(compared) >= need:
            entry["ratio"] = unexplained / paid
            entry["state"] = "eligible"
        elif paid > 0:
            entry["state"] = "too_few_days"
        entries[vehicle_id] = entry
    eligible = [e for e in entries.values() if e["state"] == "eligible"]
    for entry in eligible:
        if len(eligible) < int(settings.peer_min_cars):
            entry["state"] = "too_few_cars"
            continue
        peers = [e["ratio"] for e in eligible if e is not entry]
        median = statistics.median(peers)
        floor = max(median, settings.tol_pct)
        entry["peer_count"] = len(peers)
        entry["peer_median_ratio"] = median
        entry["floor_ratio"] = floor
        entry["multiple"] = entry["ratio"] / floor
        entry["state"] = "noted" if entry["ratio"] > settings.peer_multiple * floor + 1e-12 else "compared"
    return sorted(entries.values(), key=lambda e: e["vehicle_id"])
