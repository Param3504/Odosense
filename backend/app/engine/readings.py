from dataclasses import dataclass
from datetime import datetime

from app.engine.distance import (
    _group_trips,
    _odometer_distance,
    _primary,
    choose_series,
    effective_resolution,
    reading_resolution,
    reset_times,
)
from app.engine.tripmeter import Point, find_trip_meter


@dataclass(frozen=True)
class UsedReading:
    id: int
    recorded_at: datetime
    reading_km: float
    source: str


def _span(grouped, source_map, vehicle, settings, first, second):
    start, start_km = first
    end, end_km = second
    primary = _primary(grouped, source_map, start, end)
    raw = end_km - start_km
    count = max(1, (end.date() - start.date()).days)
    wrapped = raw < 0 and _odometer_distance(raw, count, vehicle, settings)[1]
    return {
        "raw": raw,
        "gps": primary["gps_km"],
        "full": primary["coverage"] == "all_movement",
        "wrapped": wrapped,
        "tol": max(settings.tol_abs_km, settings.tol_pct * abs(raw))
        + effective_resolution(reading_resolution(vehicle), raw, settings.resolution_cap_share),
    }


def _qualifies(spans, resets, before, after):
    if any(before[0] < moment <= after[0] for moment in resets):
        return False
    first, second, merged = spans
    if not (first["full"] and second["full"] and merged["full"]):
        return False
    if first["wrapped"] or second["wrapped"] or merged["wrapped"]:
        return False
    e1 = first["raw"] - first["gps"]
    e2 = second["raw"] - second["gps"]
    if abs(e1) <= first["tol"] or abs(e2) <= second["tol"]:
        return False
    if (e1 > 0) == (e2 > 0):
        return False
    return abs(merged["raw"] - merged["gps"]) <= merged["tol"]


def check_readings(readings, trips, sources, events, vehicle, settings, reviews=()):
    readings = list(readings)
    series = choose_series(readings)
    if series is None:
        return readings, []
    decided = {r.odometer_reading_id: r for r in reviews}
    grouped = _group_trips(trips)
    source_map = {s.name: s for s in sources}
    resets = reset_times(events)
    full = sorted((r for r in readings if r.source == series), key=lambda r: r.recorded_at)
    full_figures = []
    for reading in full:
        review = decided.get(reading.id)
        corrected = review is not None and review.status == "corrected" and review.corrected_km is not None
        full_figures.append(review.corrected_km if corrected else reading.reading_km)
    meter = {
        h["id"]: h["level_km"]
        for h in find_trip_meter(
            [Point(r.id, r.recorded_at, r.reading_km, km, r.id in decided) for r, km in zip(full, full_figures)],
            resets,
            vehicle,
            settings,
        )
    }
    kept = [(r, km) for r, km in zip(full, full_figures) if r.id not in meter]
    ordered = [r for r, _ in kept]
    figures = [km for _, km in kept]
    points = [(r.recorded_at, km) for r, km in zip(ordered, figures)]

    def spans_around(i):
        before, here, after = points[i - 1], points[i], points[i + 1]
        return (
            _span(grouped, source_map, vehicle, settings, before, here),
            _span(grouped, source_map, vehicle, settings, here, after),
            _span(grouped, source_map, vehicle, settings, before, after),
        )

    qualifying = [False] * len(ordered)
    for i in range(1, len(ordered) - 1):
        if ordered[i].id in decided:
            continue
        qualifying[i] = _qualifies(spans_around(i), resets, points[i - 1], points[i + 1])
    held_ids = set()
    results = []
    for i, reading in enumerate(ordered):
        review = decided.get(reading.id)
        interior = 0 < i < len(ordered) - 1
        is_held = interior and qualifying[i] and not qualifying[i - 1] and not qualifying[i + 1]
        if not is_held and review is None:
            continue
        row = {
            "odometer_reading_id": reading.id,
            "state": "held" if is_held else review.status,
            "reading_km": reading.reading_km,
            "used_km": None if is_held else figures[i],
            "previous_km": None,
            "next_km": None,
            "previous_recorded_at": None,
            "next_recorded_at": None,
            "previous_gps_km": None,
            "next_gps_km": None,
            "first_error_km": None,
            "second_error_km": None,
            "hold_reason": "wrong_reading" if is_held else None,
            "level_km": None,
            "recorded_at": reading.recorded_at,
        }
        if interior:
            first, second, _ = spans_around(i)
            row.update(
                previous_km=points[i - 1][1],
                next_km=points[i + 1][1],
                previous_recorded_at=points[i - 1][0],
                next_recorded_at=points[i + 1][0],
                previous_gps_km=round(first["gps"], 3),
                next_gps_km=round(second["gps"], 3),
                first_error_km=round(first["raw"] - first["gps"], 3),
                second_error_km=round(second["raw"] - second["gps"], 3),
            )
        if is_held:
            held_ids.add(reading.id)
        results.append(row)
    for reading in full:
        if reading.id not in meter:
            continue
        before = [p for p in points if p[0] < reading.recorded_at]
        after = [p for p in points if p[0] > reading.recorded_at]
        results.append(
            {
                "odometer_reading_id": reading.id,
                "state": "held",
                "reading_km": reading.reading_km,
                "used_km": None,
                "previous_km": before[-1][1] if before else None,
                "next_km": after[0][1] if after else None,
                "previous_recorded_at": before[-1][0] if before else None,
                "next_recorded_at": after[0][0] if after else None,
                "previous_gps_km": None,
                "next_gps_km": None,
                "first_error_km": None,
                "second_error_km": None,
                "hold_reason": "trip_meter",
                "level_km": meter[reading.id],
                "recorded_at": reading.recorded_at,
            }
        )
        held_ids.add(reading.id)
    corrected = {r.id: km for r, km in zip(full, full_figures) if km != r.reading_km}
    used = []
    for reading in readings:
        if reading.id in held_ids:
            continue
        if reading.id in corrected:
            reading = UsedReading(reading.id, reading.recorded_at, corrected[reading.id], reading.source)
        used.append(reading)
    return used, results


def mark_joined_days(days, used, results, series):
    held = [r["recorded_at"] for r in results if r["state"] == "held"]
    if not held:
        return
    times = sorted(r.recorded_at for r in used if r.source == series)
    for moment in held:
        earlier = [t for t in times if t < moment]
        later = [t for t in times if t > moment]
        if not earlier or not later:
            continue
        first, last = earlier[-1].date(), later[0].date()
        for row in days:
            if first < row["day"] <= last and row["reason"] in (None, "multi_day_interval"):
                row["reason"] = "reading_held"
