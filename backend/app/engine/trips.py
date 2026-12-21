from datetime import timedelta

UNDECIDED = "undecided"
TOUCHED_REASONS = (None, "multi_day_interval", "cause_unknown", "tracker_online_no_trips")


def trip_speed(trip):
    hours = (trip.ended_at - trip.started_at).total_seconds() / 3600
    if hours <= 0:
        return None
    return trip.distance_km / hours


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
