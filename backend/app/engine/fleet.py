import statistics
from datetime import timedelta

from app.engine.explain import notice_text, source_unit_text
from app.engine.figures import shown

GPS_LOSS = "gps_loss"
SOURCE_UNIT = "source_unit"
UNIT_FACTORS = ((0.6214, "miles"),)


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


def _plain(value):
    return shown(value, "km")


def _unit_compared(row, settings):
    if not row.counts_for_persistence or getattr(row, "settling", False):
        return False
    if not row.gps_km or not row.odo_km or row.gps_km <= 0 or row.odo_km <= 0:
        return False
    if row.state == "ok" and row.problem == "none":
        return True
    return row.state == "gap" and row.problem == "gps_shortfall" and not lost_gps(row, settings)


def _near(ratio, factor, band):
    return abs(ratio - factor) / factor <= band + 1e-9


def _unit_notice(day, source, cars, factor, label, window, per_car, settings):
    gps = sum(c["gps_km"] for c in cars)
    odo = sum(c["odo_km"] for c in cars)
    ratio = gps / odo
    percent = round(ratio * 100)
    entries = [
        {
            "vehicle_id": c["vehicle_id"],
            "gps_km": round(c["gps_km"], 1),
            "odo_km": round(c["odo_km"], 1),
            "ratio": round(c["gps_km"] / c["odo_km"], 4),
            "days": c["days"],
        }
        for c in cars
    ]
    entries[0].update(
        source=source,
        factor=factor,
        label=label,
        window_days=window,
        source_gps_km=round(gps, 1),
        source_odo_km=round(odo, 1),
        source_ratio=round(ratio, 4),
        percent=percent,
        per_car=per_car,
    )
    ids = sorted(c["vehicle_id"] for c in cars)
    message = source_unit_text(
        per_car,
        len(cars),
        source,
        percent,
        window,
        _plain(gps),
        _plain(odo),
        label,
    )
    return {
        "day": day,
        "problem": SOURCE_UNIT,
        "kind": "note",
        "vehicle_ids": ids,
        "cars_key": (",".join(str(i) for i in ids) + "|" + source)[:120],
        "cars_affected": len(cars),
        "cars_assessed": len(cars),
        "run_start": day,
        "run_days": 1,
        "standing": False,
        "code": SOURCE_UNIT,
        "car_checks": entries,
        "message": message,
    }


def build_source_units(rows, live_ids, settings, latest_day):
    if latest_day is None:
        return []
    window = int(settings.unit_days)
    first = latest_day - timedelta(days=window - 1)
    sums = {}
    for row in rows:
        if row.vehicle_id not in live_ids or row.trip_source is None:
            continue
        if not (first <= row.day <= latest_day) or not _unit_compared(row, settings):
            continue
        entry = sums.setdefault(
            (row.trip_source, row.vehicle_id),
            {"vehicle_id": row.vehicle_id, "gps_km": 0.0, "odo_km": 0.0, "days": 0},
        )
        entry["gps_km"] += row.gps_km
        entry["odo_km"] += row.odo_km
        entry["days"] += 1
    by_source = {}
    for (source, _), entry in sums.items():
        if entry["days"] >= int(settings.unit_min_days):
            by_source.setdefault(source, []).append(entry)
    notices = []
    for source in sorted(by_source):
        cars = sorted(by_source[source], key=lambda c: c["vehicle_id"])
        for factor, label in UNIT_FACTORS:
            near = [c for c in cars if _near(c["gps_km"] / c["odo_km"], factor, settings.unit_band)]
            if len(cars) >= int(settings.unit_min_cars):
                if len(near) == len(cars):
                    notices.append(
                        _unit_notice(latest_day, source, cars, factor, label, window, False, settings)
                    )
                    break
            elif near:
                for car in near:
                    notices.append(
                        _unit_notice(latest_day, source, [car], factor, label, window, True, settings)
                    )
                break
    return notices


PEER_COMPARED_STATES = ("ok", "gap", "calibrating")


def peer_text(entry, registration):
    percent = entry["ratio"] * 100
    median = entry["peer_median_ratio"] * 100
    floor = ""
    if entry["floor_ratio"] is not None and entry["floor_ratio"] > entry["peer_median_ratio"]:
        floor = f" (read as {shown(entry['floor_ratio'] * 100, 'percent')} percent, the usual tolerance)"
    return (
        f"{registration}: over {entry['days']} days from {entry['window_start']} to {entry['window_end']}, "
        f"{shown(entry['unexplained_km'], 'km')} km of {shown(entry['paid_km'], 'km')} paid km ({shown(percent, 'percent')} percent) "
        f"were not explained by trips. The other {entry['peer_count']} paid-only cars are at {shown(median, 'percent')} percent "
        f"in the middle{floor}, so this car is {shown(entry['multiple'], 'multiple')} times as high. Cars on different "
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
