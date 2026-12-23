from collections import namedtuple

from app.engine.distance import _odometer_distance

Point = namedtuple("Point", "id at km used reviewed")


def _segments(points, resets):
    return [sum(1 for moment in resets if moment <= p.at) for p in points]


def _lows(points, resets, vehicle, settings):
    segment = _segments(points, resets)
    low = {}
    level_before = {}
    top = {}
    for i, point in enumerate(points):
        key = segment[i]
        level = top.get(key)
        level_before[i] = level
        if level is not None and point.km < settings.trip_meter_low_share * level:
            previous = points[i - 1]
            raw = point.km - previous.used
            wrapped = False
            if raw < 0:
                count = max(1, (point.at.date() - previous.at.date()).days)
                wrapped = _odometer_distance(raw, count, vehicle, settings)[1]
            if not wrapped:
                low[i] = level
        top[key] = point.used if level is None else max(level, point.used)
    return low, level_before, segment


def find_trip_meter(ordered, resets, vehicle, settings):
    points = list(ordered)
    low, level_before, segment = _lows(points, resets, vehicle, settings)
    returning = []
    for i, level in low.items():
        if any(
            points[j].used >= level and segment[j] == segment[i] and j not in low
            for j in range(i + 1, len(points))
        ):
            returning.append(i)
    returning.sort()
    period = settings.trip_meter_period_days
    need = int(settings.trip_meter_min_count)
    members = set()
    for i in returning:
        window = [
            j
            for j in returning
            if 0 <= (points[j].at.date() - points[i].at.date()).days < period
        ]
        if len(window) >= need:
            members.update(window)
    return [
        {"id": points[i].id, "level_km": low[i]}
        for i in sorted(members)
        if not points[i].reviewed
    ]
