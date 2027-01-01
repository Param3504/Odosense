import csv
import io
import re

from app.engine.figures import shown

NOT_JUDGED = "not judged"
NOT_PRICED = "not priced"
JOIN = " | "
NUMBER = re.compile(r"-?\d+(\.\d+)?")

COLUMNS = (
    "row_kind",
    "registration",
    "energy_type",
    "unit",
    "measure_point",
    "period_start",
    "period_end",
    "period_rule",
    "as_of",
    "data_through",
    "freshness",
    "report_lag",
    "upload_refused",
    "value_not_estimated",
    "retired_on",
    "retired_in_period",
    "retired_text",
    "days_with_rows",
    "days_judged",
    "days_not_judged",
    "compared_days",
    "gps_km",
    "odometer_km",
    "unexplained_km",
    "gps_exceeds_odometer_km",
    "on_gap_days_km",
    "within_tolerance_km",
    "learning_km",
    "not_compared_gps_km",
    "not_compared_days",
    "used_qty",
    "expected_qty",
    "gap_qty",
    "gap_unconfirmed_qty",
    "not_judged_qty",
    "recorded_qty",
    "recorded_held_qty",
    "recorded_value",
    "currency",
    "not_fully_checked",
    "decisions",
    "decisions_leaving_evidence_out",
    "caveats",
)

ALL_CARS = "all cars"

HEADERS = {"days_judged": "days_judged (days judged as part of a longer reading are not in this column)"}


def _figure(block, key):
    return block[f"{key}_shown"]


def _context(summary):
    fresh = summary["freshness"]
    lag = summary["report_lag"]
    return {
        "period_start": summary["start"] or "",
        "period_end": summary["end"] or "",
        "period_rule": summary["period_rule"] or "",
        "as_of": summary["as_of"],
        "data_through": summary["data_through"] or "",
        "freshness": fresh["message"] or "current",
        "report_lag": lag["message"] or "none",
        "upload_refused": summary["upload_refused"]["text"] or "none",
        "value_not_estimated": summary["value_not_estimated"]["text"] or "none",
    }


def _distance(block):
    split = block["split"]
    return {
        "compared_days": block["compared_days"],
        "gps_km": _figure(block, "gps_km"),
        "odometer_km": _figure(block, "odometer_km"),
        "unexplained_km": _figure(block, "unexplained_km"),
        "gps_exceeds_odometer_km": _figure(block, "gps_exceeds_odometer_km"),
        "on_gap_days_km": _figure(split["on_gap_days"], "km") if block["compared_days"] else NOT_JUDGED,
        "within_tolerance_km": _figure(split["within_tolerance"], "km") if block["compared_days"] else NOT_JUDGED,
        "learning_km": _figure(split["learning"], "km") if block["compared_days"] else NOT_JUDGED,
        "not_compared_gps_km": block["not_compared"]["gps_km_shown"],
        "not_compared_days": block["not_compared"]["days"],
    }


def _keys(energy, recorded):
    found = {}
    for e in energy:
        found[(e["energy_type"], e["unit"], e["measure_point"])] = None
    for r in recorded:
        found[(r["energy_type"], r["unit"], r["measure_point"])] = None
    return sorted(found, key=lambda k: tuple(str(p) for p in k))


def _energy_rows(kind, registration, context, energy, recorded):
    by_energy = {(e["energy_type"], e["unit"], e["measure_point"]): e for e in energy}
    by_recorded = {(r["energy_type"], r["unit"], r["measure_point"]): r for r in recorded}
    rows = []
    for key in _keys(energy, recorded):
        e = by_energy.get(key)
        r = by_recorded.get(key)
        row = {
            "row_kind": kind,
            "registration": registration,
            "energy_type": key[0],
            "unit": key[1],
            "measure_point": key[2] or "",
            **context,
            "used_qty": _figure(e, "used_qty") if e else NOT_JUDGED,
            "expected_qty": _figure(e, "expected_qty") if e else NOT_JUDGED,
            "gap_qty": _figure(e, "gap_qty") if e else NOT_JUDGED,
            "gap_unconfirmed_qty": _figure(e, "gap_unconfirmed_qty") if e else NOT_JUDGED,
            "not_judged_qty": _figure(e, "not_judged_qty") if e else NOT_JUDGED,
            "recorded_qty": r["quantity_shown"] if r else shown(0, key[1]),
            "recorded_held_qty": r["held_quantity_shown"] if r else shown(0, key[1]),
            "recorded_value": "",
            "currency": "",
        }
        if r:
            row["recorded_value"] = NOT_PRICED if r["value"] is None else r["value_shown"]
            row["currency"] = r["currency"] if r["value"] is not None and r["currency"] else ""
        rows.append(row)
    return rows


def summary_to_rows(summary: dict) -> list:
    context = _context(summary)
    rows = []
    for car in summary["cars"]:
        days = car["days"]
        row = {
            "row_kind": "car",
            "registration": car["registration"],
            **context,
            "retired_on": car["retired_on"] or "",
            "retired_text": car["retired_text"] or "",
            "days_with_rows": days["with_rows"],
            "days_judged": days["judged"],
            "days_not_judged": days["not_judged"],
            **_distance(car["distance"]),
            "not_fully_checked": "yes" if car["not_fully_checked"] else "no",
            "decisions": car["decisions"]["count"],
            "decisions_leaving_evidence_out": car["decisions"]["leaving_evidence_out"],
            "caveats": JOIN.join(car["caveat_lines"]),
        }
        rows.append(row)
        rows.extend(_energy_rows("energy", car["registration"], context, car["energy"], car["recorded"]))
    totals = summary["totals"]
    rows.append(
        {
            "row_kind": "total",
            "registration": ALL_CARS,
            **context,
            **_distance(totals),
            "retired_in_period": totals["retired_in_period"],
            "retired_text": totals["text"],
            "caveats": JOIN.join(filter(None, (summary["figures_note"], summary["period_caveat"]))),
        }
    )
    rows.extend(_energy_rows("total_energy", ALL_CARS, context, totals["energy"], totals["recorded"]))
    return rows


def _safe(value):
    if isinstance(value, str) and NUMBER.fullmatch(value):
        return value
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t"):
        return "'" + value
    return value


def to_csv(summary: dict) -> bytes:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, restval="", lineterminator="\r\n")
    csv.writer(buffer, lineterminator="\r\n").writerow([HEADERS.get(c, c) for c in COLUMNS])
    for row in summary_to_rows(summary):
        writer.writerow({k: _safe(v) for k, v in row.items()})
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")
