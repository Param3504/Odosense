import csv
import hashlib
import io
import json
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import load_settings
from app.ingest.matching import Resolver
from app.ingest.parsers import (
    DATE_ACCEPTED,
    DATE_COLUMNS,
    CAPACITY_UNIT_FOR_EFFICIENCY,
    DATE_SHAPE,
    NUMBER_ACCEPTED,
    NUMBER_COLUMNS,
    NUMBER_SHAPE,
    REQUIRED_COLUMNS,
    TIME_ACCEPTED,
    TIME_SHAPE,
    STATUS_NOT_COUNTED,
    ParseContext,
    Rejection,
    parse_row,
)
from app.ingest.report import UploadError, UploadTally, build_report, car_refusals, fills_summary
from app.models import (
    Device,
    DeviceSeen,
    EnergyEvent,
    EnergyTimeMeaning,
    EnergyNotCounted,
    GpsTrip,
    OdometerReading,
    TripSource,
    Upload,
    UploadIssue,
    Vehicle,
    VehicleEvent,
)
from app.registration import registration_key
from app.services.conflicts import ENERGY_FIELDS, note_conflict
from app.services.overlaps import record_overlap
from app.services.rejections import blocks_for, note_row, write_events
from app.services.holds import sync_hold_marks
from app.services.rebuild import rebuild
from app.timeutil import ist_day, now_ist

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 50000


DELIMITERS = (("semicolon", ";"), ("tab", "\t"), ("pipe", "|"))
COLUMNS_SHOWN = 20
CELL_SHOWN = 40
SAVE_AS = "Save it as CSV UTF-8 and upload it again. Nothing was loaded."


def _refuse(code: str, line, message: str):
    return UploadError(422, {"code": code, "line": line, "message": message})


def _decode(content: bytes) -> str:
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise _refuse("encoding", None, f"This file is UTF-16 text. {SAVE_AS}")
    if content[:2] == b"PK":
        raise _refuse("encoding", None, "This file is a workbook, not a CSV. Save the sheet as CSV UTF-8 and upload it again. Nothing was loaded.")
    offset = 3 if content[:3] == b"\xef\xbb\xbf" else 0
    try:
        return content[offset:].decode("utf-8")
    except UnicodeDecodeError as error:
        line = content.count(b"\n", 0, offset + error.start) + 1
        raise _refuse(
            "encoding",
            line,
            f"Line {line} has a character that is not UTF-8 (the file looks saved in a Windows or other "
            f"code page). {SAVE_AS}",
        )


def _read_rows(content: bytes, kind: str):
    if len(content) > MAX_BYTES:
        raise UploadError(413, "file is larger than 5 MB")
    text = _decode(content)
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader)
    except StopIteration:
        raise UploadError(422, "file is empty")
    columns = [c.strip().lower() for c in header]
    missing = [c for c in REQUIRED_COLUMNS[kind] if c not in columns]
    if missing:
        first_line = text.splitlines()[0] if text else ""
        for name, mark in DELIMITERS:
            cells = [c.strip().lower() for c in first_line.split(mark)]
            if all(c in cells for c in REQUIRED_COLUMNS[kind]):
                raise _refuse(
                    "delimiter",
                    1,
                    f"Line 1 looks {name} separated, not comma separated. Save the file as comma separated "
                    "CSV and upload it again. Nothing was loaded.",
                )
        found = ", ".join(c[:CELL_SHOWN] for c in header[:COLUMNS_SHOWN])
        raise UploadError(422, f"missing required columns: {', '.join(missing)}. Columns found: {found}")
    seen = set()
    for column in columns:
        if column and column in seen:
            raise _refuse("duplicate_column", 1, f"Column {column} appears twice on line 1. Nothing was loaded.")
        seen.add(column)
    rows = []
    previous_line = reader.line_num
    for values in reader:
        line = previous_line + 1
        previous_line = reader.line_num
        if not any(v.strip() for v in values):
            continue
        padded = list(values) + [""] * (len(columns) - len(values))
        rows.append((line, dict(zip(columns, padded))))
        if len(rows) > MAX_ROWS:
            raise UploadError(413, "file has more than 50000 rows")
    return rows, columns


def _bare_date_sources(rows: list, date_sources: set) -> list:
    found = set()
    for _, row in rows:
        raw = (row.get("occurred_at") or "").strip()
        if raw and not TIME_SHAPE.fullmatch(raw) and DATE_SHAPE.fullmatch(raw):
            source = (row.get("source") or "").strip() or "manual"
            if source not in date_sources:
                found.add(source)
    return sorted(found)


def _scan_dates(kind: str, rows: list, date_sources: set = frozenset()):
    specs = DATE_COLUMNS[kind]
    if not specs:
        return None
    first = last = None
    counted = 0
    for line, row in rows:
        order = sorted((spec for spec in specs if spec[0] in row), key=lambda spec: list(row).index(spec[0]))
        for column, form, *_ in order:
            raw = (row.get(column) or "").strip()
            if not raw:
                continue
            shape = TIME_SHAPE if form == "time" else DATE_SHAPE
            if kind == "energy" and column == "occurred_at" and DATE_SHAPE.fullmatch(raw) and not TIME_SHAPE.fullmatch(raw):
                source = (row.get("source") or "").strip() or "manual"
                if source in date_sources:
                    continue
                names = ", ".join(_bare_date_sources(rows, date_sources))
                raise UploadError(
                    422,
                    {
                        "code": "date_format",
                        "column": column,
                        "line": line,
                        "value": raw,
                        "accepted": TIME_ACCEPTED,
                        "sources": _bare_date_sources(rows, date_sources),
                        "message": (
                            f"Line {line}, column {column}: '{raw}' is a date without a time. "
                            f"Use {TIME_ACCEPTED}. Sources in this file with dates only: {names}. "
                            "If this source states only dates, record it as 'date only' or 'posted date' "
                            "(Fleet and sources) and send the file again. Nothing was loaded."
                        ),
                    },
                )
            if not shape.fullmatch(raw):
                accepted = TIME_ACCEPTED if form == "time" else DATE_ACCEPTED
                raise UploadError(
                    422,
                    {
                        "code": "date_format",
                        "column": column,
                        "line": line,
                        "value": raw,
                        "accepted": accepted,
                        "message": (
                            f"Line {line}, column {column}: '{raw}' is not in the accepted date format. "
                            f"Use {accepted}. In a spreadsheet, format the column as yyyy-mm-dd hh:mm "
                            "before saving as CSV. Nothing was loaded."
                        ),
                    },
                )
    required = [spec for spec in specs if len(spec) == 2]
    main, main_form = required[0]
    end_column = required[-1][0]
    for line, row in rows:
        start = _read_day(row.get(main), main_form)
        if start is None:
            continue
        counted += 1
        stop = _read_day(row.get(end_column), main_form) or start
        if first is None or start < first:
            first = start
        if last is None or stop > last:
            last = stop
    return {
        "column": main,
        "first": first.isoformat() if first else None,
        "last": last.isoformat() if last else None,
        "rows": counted,
    }


def _number_unit(rule, row):
    if rule is None:
        return None
    if rule in ("km", "percent"):
        return rule
    if rule == "capacity":
        return CAPACITY_UNIT_FOR_EFFICIENCY.get((row.get("efficiency_unit") or "").strip())
    return (row.get(rule) or "").strip() or None


def _scan_numbers(kind: str, rows: list, columns: list):
    specs = [spec for spec in NUMBER_COLUMNS[kind] if spec[0] in columns]
    if not specs:
        return []
    order = sorted(specs, key=lambda spec: columns.index(spec[0]))
    seen = {}
    for line, row in rows:
        for column, rule in order:
            raw = (row.get(column) or "").strip()
            if not raw:
                continue
            if not NUMBER_SHAPE.fullmatch(raw):
                raise UploadError(
                    422,
                    {
                        "code": "number_format",
                        "column": column,
                        "line": line,
                        "value": raw,
                        "accepted": NUMBER_ACCEPTED,
                        "message": (
                            f"Line {line}, column {column}: '{raw}' is not a plain number. "
                            f"Use {NUMBER_ACCEPTED}. In a spreadsheet, format the column as a "
                            "plain number (no thousands separator) before saving as CSV. "
                            "Nothing was loaded."
                        ),
                    },
                )
            value = float(raw)
            key = (column, _number_unit(rule, row))
            entry = seen.get(key)
            if entry is None:
                seen[key] = {"column": column, "unit": key[1], "min": value, "max": value, "rows": 1}
            else:
                entry["min"] = min(entry["min"], value)
                entry["max"] = max(entry["max"], value)
                entry["rows"] += 1
    names = [spec[0] for spec in order]
    return sorted(seen.values(), key=lambda entry: names.index(entry["column"]))


def _read_day(raw, form):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        if form == "date":
            return date.fromisoformat(raw)
        return ist_day(datetime.fromisoformat(raw))
    except ValueError:
        return None


def _after_retirement(tally, line, vehicle, moment):
    if vehicle.retired_on is None:
        return
    day = moment.date() if hasattr(moment, "date") else moment
    if day > vehicle.retired_on:
        tally.issue(line, "info", "after retirement date")


def _future(tally, line, moment):
    day = ist_day(moment) if isinstance(moment, datetime) else moment
    if day > now_ist().date():
        tally.issue(line, "info", "dated in the future")


def _check_device(session, owner_id, serial):
    if serial is None:
        return None
    device = session.scalars(select(Device).where(Device.serial == serial)).first()
    if device is not None and device.owner_id != owner_id:
        return f"unknown device {serial}"
    return None


def _resolve_device(session, owner_id, vehicle_id, serial):
    if serial is None:
        return None
    device = session.scalars(select(Device).where(Device.serial == serial)).first()
    if device is None:
        device = Device(owner_id=owner_id, vehicle_id=vehicle_id, kind="obd", serial=serial)
        session.add(device)
        session.flush()
    return device.id


def _load_vehicle(session, owner_id, parsed, tally, line, settings, existing, resolver):
    current = existing.get(parsed["registration"])
    if current is not None:
        same = (
            current.model == parsed["model"]
            and current.energy_type == parsed["energy_type"]
            and current.baseline_efficiency == parsed["baseline_efficiency"]
            and current.efficiency_unit == parsed["efficiency_unit"]
            and (
                parsed["odometer_max_km"] is None
                or current.odometer_max_km == parsed["odometer_max_km"]
            )
            and (
                parsed["capacity_qty"] is None
                or current.capacity_qty == parsed["capacity_qty"]
            )
        )
        if same:
            tally.issue(line, "duplicate", f"vehicle {parsed['registration']} already exists")
        else:
            tally.issue(
                line, "conflict", f"vehicle {parsed['registration']} exists with different values"
            )
        return
    limit = int(settings.max_vehicles)
    if sum(1 for v in existing.values() if v.retired_on is None) >= limit:
        tally.issue(line, "rejected", f"fleet limit of {limit} cars reached", "fleet_limit")
        return
    vehicle = Vehicle(
        owner_id=owner_id, registration_key=registration_key(parsed["registration"]), **parsed
    )
    session.add(vehicle)
    session.flush()
    existing[vehicle.registration] = vehicle
    resolver.add_car(vehicle)
    tally.loaded += 1
    tally.touch(vehicle.id, None)


def _load_odometer(session, owner_id, parsed, tally, line):
    vehicle = parsed["vehicle"]
    error = _check_device(session, owner_id, parsed["device_serial"])
    if error:
        tally.issue(line, "rejected", error, "device")
        return
    current = session.scalars(
        select(OdometerReading).where(
            OdometerReading.vehicle_id == vehicle.id,
            OdometerReading.source == parsed["source"],
            OdometerReading.recorded_at == parsed["recorded_at"],
        )
    ).first()
    if current is not None:
        if current.reading_km == parsed["reading_km"]:
            tally.issue(line, "duplicate", "odometer reading already loaded")
        else:
            tally.issue(line, "conflict", "odometer reading exists with a different value")
            note_conflict(
                session,
                tally,
                owner_id,
                vehicle,
                "reading",
                current.id,
                {"reading_km": current.reading_km},
                {"reading_km": parsed["reading_km"]},
                "km",
                True,
                line,
            )
        return
    device_id = _resolve_device(session, owner_id, vehicle.id, parsed["device_serial"])
    session.add(
        OdometerReading(
            owner_id=owner_id,
            vehicle_id=vehicle.id,
            device_id=device_id,
            recorded_at=parsed["recorded_at"],
            reading_km=parsed["reading_km"],
            source=parsed["source"],
        )
    )
    session.flush()
    tally.loaded += 1
    tally.touch(vehicle.id, parsed["recorded_at"])
    _after_retirement(tally, line, vehicle, parsed["recorded_at"])
    _future(tally, line, parsed["recorded_at"])


def _load_trip(session, owner_id, parsed, tally, line, settings):
    vehicle = parsed["vehicle"]
    error = _check_device(session, owner_id, parsed["device_serial"])
    if error:
        tally.issue(line, "rejected", error, "device")
        return
    current = session.scalars(
        select(GpsTrip).where(
            GpsTrip.vehicle_id == vehicle.id,
            GpsTrip.source == parsed["source"],
            GpsTrip.started_at == parsed["started_at"],
            GpsTrip.ended_at == parsed["ended_at"],
        )
    ).first()
    if current is not None:
        if current.distance_km == parsed["distance_km"]:
            tally.issue(line, "duplicate", "trip already loaded")
        else:
            tally.issue(line, "conflict", "trip exists with a different distance")
            note_conflict(
                session,
                tally,
                owner_id,
                vehicle,
                "trip",
                current.id,
                {"distance_km": current.distance_km},
                {"distance_km": parsed["distance_km"]},
                "km",
                True,
                line,
            )
        return
    overlapping = list(
        session.scalars(
            select(GpsTrip)
            .where(
                GpsTrip.vehicle_id == vehicle.id,
                GpsTrip.source == parsed["source"],
                GpsTrip.started_at < parsed["ended_at"],
                GpsTrip.ended_at > parsed["started_at"],
            )
            .order_by(GpsTrip.id)
        )
    )
    if overlapping:
        first = overlapping[0]
        tally.issue(
            line,
            "overlap",
            f"trip overlaps an existing trip from {first.started_at.isoformat()} "
            f"to {first.ended_at.isoformat()} for the same car and source",
            "overlap",
        )
        record_overlap(
            session,
            tally,
            owner_id,
            vehicle,
            parsed,
            overlapping,
            line,
            settings,
            lambda: _resolve_device(session, owner_id, vehicle.id, parsed["device_serial"]),
        )
        return
    device_id = _resolve_device(session, owner_id, vehicle.id, parsed["device_serial"])
    session.add(
        GpsTrip(
            owner_id=owner_id,
            vehicle_id=vehicle.id,
            device_id=device_id,
            started_at=parsed["started_at"],
            ended_at=parsed["ended_at"],
            distance_km=parsed["distance_km"],
            source=parsed["source"],
        )
    )
    session.flush()
    tally.loaded += 1
    tally.touch(vehicle.id, parsed["started_at"])
    _after_retirement(tally, line, vehicle, parsed["started_at"])
    _future(tally, line, parsed["started_at"])


def _load_not_counted(session, owner_id, parsed, tally, line):
    vehicle = parsed["vehicle"]
    error = _check_device(session, owner_id, parsed["device_serial"])
    if error:
        tally.issue(line, "rejected", error, "device")
        return
    same = session.scalars(
        select(EnergyNotCounted).where(
            EnergyNotCounted.vehicle_id == vehicle.id,
            EnergyNotCounted.source == parsed["source"],
            EnergyNotCounted.occurred_at == parsed["occurred_at"],
            EnergyNotCounted.event_type == parsed["event_type"],
            EnergyNotCounted.energy_type == parsed["energy_type"],
            EnergyNotCounted.status == parsed["status"],
        )
    ).first()
    if same is not None:
        tally.issue(line, "duplicate", "energy row already stored as not counted")
        return
    stored = session.scalars(
        select(EnergyEvent).where(
            EnergyEvent.vehicle_id == vehicle.id,
            EnergyEvent.source == parsed["source"],
            EnergyEvent.occurred_at == parsed["occurred_at"],
            EnergyEvent.event_type == parsed["event_type"],
            EnergyEvent.energy_type == parsed["energy_type"],
        )
    ).first()
    if stored is not None:
        tally.issue(
            line,
            "reported_cancelled",
            f"reported {parsed['status']} after it was counted: the fill still counts; see the report",
        )
    device_id = _resolve_device(session, owner_id, vehicle.id, parsed["device_serial"])
    record = EnergyNotCounted(
        owner_id=owner_id,
        vehicle_id=vehicle.id,
        device_id=device_id,
        occurred_at=parsed["occurred_at"],
        event_type=parsed["event_type"],
        energy_type=parsed["energy_type"],
        measure_point=parsed["measure_point"],
        quantity=parsed["quantity"],
        unit=parsed["unit"],
        status=parsed["status"],
        source=parsed["source"],
        upload_id=None,
        row_number=line,
        counted_event_id=stored.id if stored is not None else None,
        session_started_at=parsed["session_started_at"],
        time_stated=parsed["time_stated"],
    )
    session.add(record)
    session.flush()
    tally.not_counted += 1
    tally.not_counted_rows.append(record)
    _after_retirement(tally, line, vehicle, parsed["occurred_at"])


def _load_energy(session, owner_id, parsed, tally, line):
    vehicle = parsed["vehicle"]
    error = _check_device(session, owner_id, parsed["device_serial"])
    if error:
        tally.issue(line, "rejected", error, "device")
        return
    current = session.scalars(
        select(EnergyEvent).where(
            EnergyEvent.vehicle_id == vehicle.id,
            EnergyEvent.source == parsed["source"],
            EnergyEvent.occurred_at == parsed["occurred_at"],
            EnergyEvent.event_type == parsed["event_type"],
            EnergyEvent.energy_type == parsed["energy_type"],
        )
    ).first()
    if current is not None:
        differing = [name for name in ENERGY_FIELDS if getattr(current, name) != parsed[name]]
        if not differing:
            tally.issue(line, "duplicate", "energy event already loaded")
        else:
            tally.issue(line, "conflict", "energy event exists with different values")
            actionable = not (
                "odometer_km" in differing and (current.odometer_km is None or parsed["odometer_km"] is None)
            )
            note_conflict(
                session,
                tally,
                owner_id,
                vehicle,
                "fill",
                current.id,
                {name: getattr(current, name) for name in differing},
                {name: parsed[name] for name in differing},
                current.unit,
                actionable,
                line,
            )
        return
    device_id = _resolve_device(session, owner_id, vehicle.id, parsed["device_serial"])
    values = {k: v for k, v in parsed.items() if k not in ("vehicle", "device_serial", "status", "is_full_stated")}
    session.add(
        EnergyEvent(
            owner_id=owner_id,
            vehicle_id=vehicle.id,
            device_id=device_id,
            full_stated=parsed["is_full_stated"] is not None,
            **values,
        )
    )
    session.flush()
    tally.loaded += 1
    tally.touch(vehicle.id, parsed["occurred_at"])
    _after_retirement(tally, line, vehicle, parsed["occurred_at"])
    _future(tally, line, parsed["occurred_at"])


def _load_device_seen(session, owner_id, parsed, tally, line):
    vehicle = parsed["vehicle"]
    error = _check_device(session, owner_id, parsed["device_serial"])
    if error:
        tally.issue(line, "rejected", error, "device")
        return
    device_id = _resolve_device(session, owner_id, vehicle.id, parsed["device_serial"])
    current = session.scalars(
        select(DeviceSeen).where(
            DeviceSeen.device_id == device_id, DeviceSeen.seen_on == parsed["seen_on"]
        )
    ).first()
    if current is not None:
        if current.vehicle_id == vehicle.id:
            tally.issue(line, "duplicate", "device_seen row already loaded")
        else:
            tally.issue(line, "conflict", "device was already seen on that date for another car")
        return
    session.add(
        DeviceSeen(
            owner_id=owner_id,
            vehicle_id=vehicle.id,
            device_id=device_id,
            seen_on=parsed["seen_on"],
        )
    )
    session.flush()
    tally.loaded += 1
    tally.touch(vehicle.id, parsed["seen_on"])
    _after_retirement(tally, line, vehicle, parsed["seen_on"])
    _future(tally, line, parsed["seen_on"])


def _load_vehicle_event(session, owner_id, parsed, tally, line):
    vehicle = parsed["vehicle"]
    error = _check_device(session, owner_id, parsed["device_serial"])
    if error:
        tally.issue(line, "rejected", error, "device")
        return
    current = session.scalars(
        select(VehicleEvent).where(
            VehicleEvent.vehicle_id == vehicle.id,
            VehicleEvent.kind == parsed["kind"],
            VehicleEvent.effective_at == parsed["effective_at"],
        )
    ).first()
    if current is not None:
        same = (
            current.note == parsed["note"]
            and current.new_energy_type == parsed["new_energy_type"]
            and current.new_baseline_efficiency == parsed["new_baseline_efficiency"]
            and current.new_efficiency_unit == parsed["new_efficiency_unit"]
        )
        if same:
            tally.issue(line, "duplicate", "vehicle event already loaded")
        else:
            tally.issue(line, "conflict", "vehicle event exists with different details")
        return
    device_id = _resolve_device(session, owner_id, vehicle.id, parsed["device_serial"])
    session.add(
        VehicleEvent(
            owner_id=owner_id,
            vehicle_id=vehicle.id,
            kind=parsed["kind"],
            effective_at=parsed["effective_at"],
            device_id=device_id,
            note=parsed["note"],
            new_energy_type=parsed["new_energy_type"],
            new_baseline_efficiency=parsed["new_baseline_efficiency"],
            new_efficiency_unit=parsed["new_efficiency_unit"],
        )
    )
    session.flush()
    tally.loaded += 1
    tally.touch(vehicle.id, parsed["effective_at"])
    _after_retirement(tally, line, vehicle, parsed["effective_at"])


def load_file(session: Session, owner_id: int, kind: str, filename: str, content: bytes) -> dict:
    rows, columns = _read_rows(content, kind)
    date_sources = {
        m.source
        for m in session.scalars(
            select(EnergyTimeMeaning).where(
                EnergyTimeMeaning.owner_id == owner_id,
                EnergyTimeMeaning.meaning.in_(("date_only", "posted_date")),
            )
        )
    }
    dates_read = _scan_dates(kind, rows, date_sources)
    numbers_read = _scan_numbers(kind, rows, columns) if NUMBER_COLUMNS[kind] else None
    settings = load_settings(session, owner_id)
    existing = {
        v.registration: v
        for v in session.scalars(select(Vehicle).where(Vehicle.owner_id == owner_id))
    }
    changes = {}
    for event in session.scalars(
        select(VehicleEvent)
        .where(VehicleEvent.owner_id == owner_id, VehicleEvent.kind == "energy_type_change")
        .order_by(VehicleEvent.effective_at)
    ):
        changes.setdefault(event.vehicle_id, []).append((event.effective_at, event.new_energy_type))
    context = ParseContext(
        date_sources=date_sources,
        type_changes=changes,
        vehicles=existing,
        sources={
            s.name
            for s in session.scalars(select(TripSource).where(TripSource.owner_id == owner_id))
        },
    )
    tally = UploadTally(total=len(rows))
    resolver = Resolver(session, owner_id, settings.reg_match_min_len, tally)
    for line, row in rows:
        raw = (row.get("registration") or "").strip()
        mark = len(tally.issues)
        loaded_before = tally.loaded
        overlaps_before = len(tally.overlap_records)
        energy_car = None
        new_plate = False
        if raw:
            outcome, car = resolver.resolve(raw)
            new_plate = outcome == "new" and kind == "energy"
            if outcome == "car":
                energy_car = car
            if outcome == "invalid":
                tally.issue(line, "rejected", "registration has no letters or digits", "invalid_registration")
                note_row(tally, kind, line, row, raw, None, mark, loaded_before, overlaps_before)
                continue
            if outcome == "held":
                tally.issue(line, "held", f"held: looks like car {car.registration}; not loaded")
                continue
            if outcome == "car":
                if raw != car.registration:
                    tally.issue(line, "matched", f"matched to car {car.registration}")
                    row["registration"] = car.registration
        parsed = parse_row(kind, row, context)
        if kind == "energy" and energy_car is not None:
            tally.count_car_row(energy_car, line, parsed if isinstance(parsed, Rejection) else None)
        if isinstance(parsed, Rejection):
            tally.issue(line, "rejected", parsed.reason, parsed.reason_code)
        elif kind == "vehicles":
            _load_vehicle(session, owner_id, parsed, tally, line, settings, existing, resolver)
        elif kind == "odometer":
            _load_odometer(session, owner_id, parsed, tally, line)
        elif kind == "trips":
            _load_trip(session, owner_id, parsed, tally, line, settings)
        elif kind == "energy" and parsed["status"] in STATUS_NOT_COUNTED:
            _load_not_counted(session, owner_id, parsed, tally, line)
        elif kind == "energy":
            tally.count_fill(parsed["vehicle"], parsed["is_full_stated"])
            _load_energy(session, owner_id, parsed, tally, line)
        elif kind == "device_seen":
            _load_device_seen(session, owner_id, parsed, tally, line)
        else:
            _load_vehicle_event(session, owner_id, parsed, tally, line)
        note_row(tally, kind, line, row, raw, energy_car, mark, loaded_before, overlaps_before, new_plate)
    upload = Upload(
        owner_id=owner_id,
        kind=kind,
        filename=filename[:255],
        sha256=hashlib.sha256(content).hexdigest(),
        uploaded_at=now_ist(),
        rows_total=tally.total,
        rows_loaded=tally.loaded,
        rows_duplicate=tally.duplicates,
        rows_rejected=tally.rejected,
        rows_overlap=tally.overlaps,
        rows_matched=tally.matched,
        rows_held=tally.held,
        rows_not_counted=tally.not_counted,
        rows_conflict=tally.conflicts,
        status_column=("status" in columns) if kind == "energy" else None,
        fills_read=fills_summary(tally, "is_full" in columns) if kind == "energy" else None,
        car_refusals=car_refusals(tally) if kind == "energy" else None,
        rebuild_state="pending" if tally.vehicle_ids else "none",
        numbers_read=json.dumps(numbers_read) if numbers_read is not None else None,
        dates_first=date.fromisoformat(dates_read["first"]) if dates_read and dates_read["first"] else None,
        dates_last=date.fromisoformat(dates_read["last"]) if dates_read and dates_read["last"] else None,
    )
    session.add(upload)
    session.flush()
    for record in tally.not_counted_rows:
        record.upload_id = upload.id
    for record in tally.conflict_records:
        record.upload_id = upload.id
    for record in tally.overlap_records:
        record.upload_id = upload.id
    for match in tally.new_matches:
        match.first_upload_id = upload.id
    for row_number, category, reason in tally.issues:
        session.add(
            UploadIssue(
                owner_id=owner_id,
                upload_id=upload.id,
                row_number=row_number,
                category=category,
                reason=reason,
            )
        )
    write_events(session, owner_id, upload.id, tally)
    if tally.conflict_records:
        session.flush()
        sync_hold_marks(session, owner_id, now_ist().date())
    session.commit()
    if tally.vehicle_ids:
        upload_id = upload.id
        try:
            rebuild(
                session,
                owner_id,
                tally.vehicle_ids,
                tally.earliest,
                now_ist(),
                "data_changed",
                upload_id=upload_id,
            )
        except Exception as error:
            session.rollback()
            upload = session.get(Upload, upload_id)
            upload.rebuild_state = "failed"
            upload.rebuild_error = type(error).__name__[:80]
            session.commit()
        else:
            session.refresh(upload)
    result = build_report(upload, kind, tally, dates_read, numbers_read)
    registrations = {
        v.id: v.registration for v in session.scalars(select(Vehicle).where(Vehicle.owner_id == owner_id))
    }
    result["rejections"] = blocks_for(session, owner_id, [upload.id], registrations)[upload.id]
    return result
