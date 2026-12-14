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
