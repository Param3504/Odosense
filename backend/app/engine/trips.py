from datetime import timedelta
from types import SimpleNamespace

UNDECIDED = "undecided"
TOUCHED_REASONS = (None, "multi_day_interval", "cause_unknown", "tracker_online_no_trips")


def trip_speed(trip):
    hours = (trip.ended_at - trip.started_at).total_seconds() / 3600
    if hours <= 0:
        return None
    return trip.distance_km / hours


def with_figure_reviews(trips, reviews):
    figures = {
        r.gps_trip_id: r.corrected_km
        for r in reviews
        if r.status == "corrected" and r.corrected_km is not None
    }
    if not figures:
        return trips
    out = []
    for trip in trips:
        if trip.id in figures:
            values = {c.name: getattr(trip, c.name) for c in trip.__table__.columns}
            values["distance_km"] = figures[trip.id]
            out.append(SimpleNamespace(**values))
        else:
            out.append(trip)
    return out


def _overlaps(first_start, first_end, second_start, second_end):
    return first_start < second_end and first_end > second_start


def covered_share(started_at, ended_at, stored):
    length = (ended_at - started_at).total_seconds()
    spans = sorted(
        (max(t.started_at, started_at), min(t.ended_at, ended_at))
        for t in stored
        if _overlaps(t.started_at, t.ended_at, started_at, ended_at)
    )
    if not spans:
        return 0.0
    if length <= 0:
        return 1.0
    covered = 0.0
    current_start, current_end = spans[0]
    for start, end in spans[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
        else:
            covered += (current_end - current_start).total_seconds()
            current_start, current_end = start, end
    covered += (current_end - current_start).total_seconds()
    return min(1.0, covered / length)


def apply_primary_device(trips, overlaps, primaries, max_speed):
    left_out = set()
    copies = []
    skipped = {}
    for source, device_id in primaries.items():
        spans = [
            (t.started_at, t.ended_at) for t in trips if t.source == source and t.device_id == device_id
        ] + [
            (o.started_at, o.ended_at) for o in overlaps if o.source == source and o.device_id == device_id
        ]
        for trip in trips:
            if trip.source == source and trip.device_id != device_id:
                if any(_overlaps(trip.started_at, trip.ended_at, a, b) for a, b in spans):
                    left_out.add(trip.id)
        for record in overlaps:
            if record.source != source or record.device_id != device_id:
                continue
            hours = (record.ended_at - record.started_at).total_seconds() / 3600
            if hours > 0 and record.distance_km / hours > max_speed:
                skipped[source] = skipped.get(source, 0) + 1
                continue
            copies.append(
                SimpleNamespace(
                    id=None,
                    owner_id=record.owner_id,
                    vehicle_id=record.vehicle_id,
                    driver_id=None,
                    device_id=record.device_id,
                    started_at=record.started_at,
                    ended_at=record.ended_at,
                    distance_km=record.distance_km,
                    source=record.source,
                )
            )
    return [t for t in trips if t.id not in left_out], copies, skipped


def overlap_notes(overlaps, stored, min_trips, primaries, skipped):
    by_id = {t.id: t for t in stored}
    groups = {}
    for record in overlaps:
        if record.device_id is None or record.kept_device_id is None or record.device_id == record.kept_device_id:
            continue
        key = (record.source, tuple(sorted((record.device_id, record.kept_device_id))))
        groups.setdefault(key, []).append(record)
    rows = []
    for (source, pair), records in sorted(groups.items()):
        if len(records) < min_trips:
            continue
        kept_ids = sorted({r.kept_trip_id for r in records})
        km_once = round(sum(by_id[i].distance_km for i in kept_ids if i in by_id), 2)
        recorded_km = round(sum(r.distance_km for r in records), 2)
        first_kept = min(records, key=lambda r: r.kept_trip_id)
        device_a = first_kept.kept_device_id
        device_b = pair[0] if pair[1] == device_a else pair[1]
        primary = primaries.get(source)
        rows.append(
            {
                "source": source,
                "device_a_id": device_a,
                "device_b_id": device_b,
                "trips": len(records),
                "km_once": km_once,
                "km_twice": round(km_once + recorded_km, 2),
                "first_day": min(r.started_at for r in records).date(),
                "last_day": max(r.started_at for r in records).date(),
                "primary_device_id": primary if primary in pair else None,
                "skipped_fast": skipped.get(source, 0) if primary in pair else 0,
            }
        )
    return rows


def check_trips(trips, settings, reviews=()):
    decided = {r.gps_trip_id: r for r in reviews}
    used = []
    results = []
    for trip in trips:
        speed = trip_speed(trip)
        review = decided.get(trip.id)
        implausible = speed is not None and speed > settings.trip_max_speed_kmh
        if review is None and not implausible:
            used.append(trip)
            continue
        state = review.status if review is not None else UNDECIDED
        if state == "confirmed":
            used.append(trip)
        results.append(
            {
                "gps_trip_id": trip.id,
                "state": state,
                "distance_km": trip.distance_km,
                "speed_kmh": None if speed is None else round(speed, 1),
                "started_at": trip.started_at,
                "ended_at": trip.ended_at,
                "source": trip.source,
                "day_figures": None,
                "held_from": None,
                "held_to": None,
                "held_days": None,
            }
        )
    return used, results


def touched_days(result):
    first = result["started_at"].date()
    last = result["ended_at"].date()
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def touches(result, row):
    if row["day"] in touched_days(result):
        return True
    start = row.get("window_start")
    end = row.get("window_end")
    return start is not None and end is not None and result["started_at"] < end and start < result["ended_at"]


def _group(days, results, state):
    chosen = [r for r in results if r["state"] == state]
    return [row for row in days if any(touches(r, row) for r in chosen)]


def _with_interval(days, rows):
    indexes = {r["interval_index"] for r in rows if r["interval_index"] is not None}
    chosen = {id(r) for r in rows}
    return [r for r in days if id(r) in chosen or r["interval_index"] in indexes]


def _record_held_days(days, results):
    for result in results:
        if result["state"] != UNDECIDED:
            continue
        held = _with_interval(days, [r for r in days if touches(result, r)])
        result.update(
            held_from=min((r["day"] for r in held), default=None),
            held_to=max((r["day"] for r in held), default=None),
            held_days=len(held) or None,
        )


def mark_trip_days(days, intervals, results):
    _record_held_days(days, results)
    held = _group(days, results, UNDECIDED)
    left_out = _group(days, results, "excluded")
    marked = set()
    for row in held:
        index = row["interval_index"]
        if index is None:
            members = [row]
        else:
            members = [r for r in days if r["interval_index"] == index]
            intervals[index].update(
                state="problem", problem="implausible_trip", unexplained_km=None, excess_km=None
            )
        for member in members:
            if id(member) in marked:
                continue
            marked.add(id(member))
            member.update(
                state="problem",
                problem="implausible_trip",
                unexplained_km=None,
                excess_km=None,
                counts_for_persistence=False,
            )
    for row in left_out:
        if id(row) not in marked and row["reason"] in TOUCHED_REASONS:
            row["reason"] = "trip_excluded"


def _view(days, intervals):
    view = {}
    for row in days:
        index = row["interval_index"]
        source = intervals[index] if index is not None else row
        view[row["day"]] = {
            "gps_km": source["gps_km"],
            "unexplained_km": source["unexplained_km"],
            "interval": index is not None,
            "row": row,
        }
    return view


def attach_day_figures(results, with_view, without_view):
    for result in results:
        if result["state"] != UNDECIDED:
            continue
        figures = []
        for day in sorted(without_view):
            lacking = without_view[day]
            having = with_view.get(day)
            if having is None or not touches(result, lacking["row"]):
                continue
            figures.append(
                {
                    "day": day.isoformat(),
                    "interval": lacking["interval"],
                    "with_trip": {"gps_km": having["gps_km"], "unexplained_km": having["unexplained_km"]},
                    "without_trip": {"gps_km": lacking["gps_km"], "unexplained_km": lacking["unexplained_km"]},
                }
            )
        result["day_figures"] = figures


def figure_views(with_run, without_run):
    return _view(*with_run), _view(*without_run)
