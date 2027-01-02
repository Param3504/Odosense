from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import load_settings
from app.engine.distance import build_days, choose_series, reset_times, set_apart_km
from app.engine.cross_car import pair_windows
from app.engine.energy import apply_overlay, baseline_check, build_energy, propose_reference, with_field_reviews
from app.engine.eras import build_eras, mark_baseline_changed
from app.engine.filltime import check_fill_times
from app.engine.trips import (
    apply_primary_device,
    attach_day_figures,
    check_trips,
    figure_views,
    mark_trip_days,
    overlap_notes,
    with_figure_reviews,
)
from app.engine.readings import check_readings, mark_joined_days
from app.engine.steps import StepPoint, find_steps
from app.engine.ratio import ignored_km_week, lapse_reason_for, propose_ratio, review_state
from app.freshness import counted, latest_counted
from app.services import references, time_meaning
from app.services.flags import run_flag_pass, run_fleet_pass, run_peer_pass
from app.services.holds import sync_hold_marks
from app.models import (
    BaselineCheck,
    BaselineConfirmation,
    DailyReconciliation,
    DeviceOverlapNote,
    DayRevision,
    DeviceSeen,
    EnergyEvent,
    EnergyEventFieldReview,
    EnergyEventFullReview,
    EnergyEventOdometerReview,
    EnergyEventResult,
    EnergyEventReview,
    EnergyEventTimeReview,
    EnergyNotice,
    EnergyWindow,
    Flag,
    GpsTrip,
    OdometerReading,
    OdometerReadingResult,
    OdometerReadingReview,
    OdometerSilence,
    OdometerStepReset,
    OdometerStepResult,
    Owner,
    ReconciliationInterval,
    SteadyRatio,
    SteadyRatioConfirmation,
    TripFigureReview,
    TripOverlap,
    TripPrimaryDevice,
    TripResult,
    TripReview,
    TripSource,
    Upload,
    Vehicle,
    VehicleEvent,
)

TOLERANCE_KM = 0.01


def _same_number(old, new):
    if old is None or new is None:
        return old is None and new is None
    return abs(old - new) <= TOLERANCE_KM


def _unchanged(old, new):
    return (
        old["state"] == new["state"]
        and old["problem"] == new["problem"]
        and _same_number(old["odo_km"], new["odo_km"])
        and _same_number(old["gps_km"], new["gps_km"])
        and _same_number(old["unexplained_km"], new["unexplained_km"])
        and old["trip_source"] == new["trip_source"]
    )


def _owner_latest_day(session, owner_id, today):
    latest_reading = latest_counted(
        session, owner_id, OdometerReading, OdometerReading.recorded_at, today
    )
    latest_trip = latest_counted(session, owner_id, GpsTrip, GpsTrip.started_at, today)
    moments = [m for m in (latest_reading, latest_trip) if m is not None]
    if not moments:
        return None
    return max(moments).date()


def _stale_vehicle_ids(session, owner_id, latest, excluded):
    if latest is None:
        return set()
    rows = session.execute(
        select(DailyReconciliation.vehicle_id, func.max(DailyReconciliation.day))
        .where(DailyReconciliation.owner_id == owner_id)
        .group_by(DailyReconciliation.vehicle_id)
    )
    return {vid for vid, last in rows if last < latest and vid not in excluded}


def _distance_view(state, problem):
    if state == "energy_pending" or (state == "problem" and problem == "energy_unverifiable"):
        return "ok", "none"
    return state, problem


def _snapshot(row):
    state, problem = _distance_view(row.state, row.problem)
    return {
        "state": state,
        "problem": problem,
        "odo_km": row.odo_km,
        "gps_km": row.gps_km,
        "unexplained_km": row.unexplained_km,
        "trip_source": row.trip_source,
        "revised_at": row.revised_at,
        "revision_count": row.revision_count,
    }


def _window_snapshot(session, vehicle_id):
    snapshot = {}
    for window in session.scalars(select(EnergyWindow).where(EnergyWindow.vehicle_id == vehicle_id)):
        if window.closed_at is not None:
            snapshot[(window.energy_type, window.opened_at)] = window
    return {
        key: {
            "state": w.state,
            "used_qty": w.used_qty,
            "distance_km": w.distance_km,
            "gap_qty": w.gap_qty,
            "revised_at": w.revised_at,
            "revision_count": w.revision_count,
            "previous_state": w.previous_state,
            "previous_gap_qty": w.previous_gap_qty,
        }
        for key, w in snapshot.items()
    }


def _window_revision(old, window, now):
    values = {
        "revised_at": old["revised_at"],
        "revision_count": old["revision_count"],
        "previous_state": old["previous_state"],
        "previous_gap_qty": old["previous_gap_qty"],
    }
    changed = (
        old["state"] != window["state"]
        or not _same_number(old["used_qty"], window["used_qty"])
        or not _same_number(old["distance_km"], window["distance_km"])
        or not _same_number(old["gap_qty"], window["gap_qty"])
    )
    if changed:
        values = {
            "revised_at": now,
            "revision_count": old["revision_count"] + 1,
            "previous_state": old["state"],
            "previous_gap_qty": old["gap_qty"],
        }
    return values


def _store_energy(session, vehicle, windows, results, notices, old_windows, now):
    owner_id = vehicle.owner_id
    ids = {}
    for window in windows:
        values = {k: v for k, v in window.items() if k not in ("index", "netted_with_index")}
        if window["closed_at"] is not None:
            old = old_windows.get((window["energy_type"], window["opened_at"]))
            if old is not None:
                values.update(_window_revision(old, window, now))
        record = EnergyWindow(owner_id=owner_id, vehicle_id=vehicle.id, **values)
        session.add(record)
        session.flush()
        ids[window["index"]] = record.id
        window["_record"] = record
    for window in windows:
        if window["netted_with_index"] is not None:
            window["_record"].netted_with_id = ids[window["netted_with_index"]]
    for result in results:
        values = {k: v for k, v in result.items() if k != "window_index"}
        session.add(
            EnergyEventResult(
                owner_id=owner_id,
                vehicle_id=vehicle.id,
                window_id=ids.get(result["window_index"]),
                **values,
            )
        )
    for notice in notices:
        values = {k: v for k, v in notice.items() if k != "window_indexes"}
        session.add(
            EnergyNotice(
                owner_id=owner_id,
                vehicle_id=vehicle.id,
                window_ids=[ids[i] for i in notice["window_indexes"]],
                **values,
            )
        )
    return ids


def store_cross_car_notices(session, owner_id):
    session.execute(
        delete(EnergyNotice).where(EnergyNotice.owner_id == owner_id, EnergyNotice.kind == "fill_other_car")
    )
    rows = list(
        session.scalars(
            select(EnergyWindow).where(
                EnergyWindow.owner_id == owner_id, EnergyWindow.state.in_(("low", "gap"))
            )
        )
    )
    windows = [
        {
            "id": r.id,
            "vehicle_id": r.vehicle_id,
            "unit": r.unit,
            "state": r.state,
            "open_day": r.open_day,
            "close_day": r.close_day,
            "gap_qty": r.gap_qty,
            "expected_uncertainty_qty": r.expected_uncertainty_qty,
        }
        for r in rows
    ]
    for pair in pair_windows(windows):
        low = pair["low"]
        session.add(
            EnergyNotice(
                owner_id=owner_id,
                vehicle_id=low["vehicle_id"],
                kind="fill_other_car",
                window_ids=[low["id"]] + [g["id"] for g in pair["partners"]],
                as_of_day=low["close_day"],
                unit=low["unit"],
                net_gap_qty=low["gap_qty"],
                code="maybe_other_car",
            )
        )


def _mark_settling(days, intervals, settings, now):
    if settings.settling_days <= 0:
        for row in days:
            row["settling"] = False
        return
    cutoff = now.date() - timedelta(days=int(settings.settling_days) - 1)
    for row in days:
        index = row["interval_index"]
        end = intervals[index]["end_day"] if index is not None else row["day"]
        row["settling"] = end >= cutoff


def _store_steady(session, vehicle, proposal, confirmation, settings, latest, days, now):
    status = proposal["status"]
    if confirmation is not None:
        close = (
            status == "proposed"
            and abs(proposal["proposed_ratio"] - confirmation.ratio) <= settings.steady_ratio_band + 1e-9
        )
        status = "confirmed" if close else "changed"
    state, applying, lapses_on = review_state(
        status,
        confirmation.confirmed_at if confirmation is not None else None,
        confirmation.reviewed_at if confirmation is not None else None,
        settings,
        now,
        confirmation.lapse_reason if confirmation is not None and confirmation.lapsed_at is not None else None,
    )
    if confirmation is not None and confirmation.lapsed_at is None and not applying:
        confirmation.lapsed_at = now
        confirmation.lapse_reason = lapse_reason_for(state)
    session.execute(delete(SteadyRatio).where(SteadyRatio.vehicle_id == vehicle.id))
    session.add(
        SteadyRatio(
            owner_id=vehicle.owner_id,
            vehicle_id=vehicle.id,
            status=status,
            proposed_ratio=proposal["proposed_ratio"],
            days_used=proposal["days_used"],
            stable_share=proposal["stable_share"],
            computed_on=latest,
            confirmed_ratio=confirmation.ratio if confirmation is not None else None,
            confirmed_at=confirmation.confirmed_at if confirmation is not None else None,
            review_state=state,
            applying=applying,
            lapses_on=lapses_on,
            ignored_km_week=ignored_km_week(
                confirmation.ratio if confirmation is not None else None, days, settings, latest
            ),
            proposed_ignored_km_week=ignored_km_week(
                proposal["proposed_ratio"], days, settings, latest
            ),
        )
    )
    return applying


def _store_silence(session, vehicle, readings, trips, energy_events, now):
    session.execute(delete(OdometerSilence).where(OdometerSilence.vehicle_id == vehicle.id))
    if vehicle.retired_on is not None:
        return
    last = max((r.recorded_at for r in readings), default=None)
    later_trips = [t for t in trips if last is None or t.started_at > last]
    later_fills = [e for e in energy_events if last is None or e.occurred_at > last]
    if not later_trips and not later_fills:
        return
    starts = [t.started_at for t in later_trips] + [e.occurred_at for e in later_fills]
    by_unit = {}
    for event in later_fills:
        entry = by_unit.setdefault(event.unit, {"unit": event.unit, "quantity": 0.0, "count": 0})
        entry["quantity"] = round(entry["quantity"] + event.quantity, 2)
        entry["count"] += 1
    session.add(
        OdometerSilence(
            owner_id=vehicle.owner_id,
            vehicle_id=vehicle.id,
            last_reading_on=last.date() if last is not None else None,
            first_activity_on=min(starts).date(),
            latest_activity_on=max(starts).date(),
            trips=len(later_trips),
            gps_km=round(sum(t.distance_km for t in later_trips), 1),
            fills=[by_unit[u] for u in sorted(by_unit)],
            built_at=now,
        )
    )


def _store_overlap_notes(session, vehicle, overlaps, stored, primaries, skipped, settings, now):
    session.execute(delete(DeviceOverlapNote).where(DeviceOverlapNote.vehicle_id == vehicle.id))
    for row in overlap_notes(overlaps, stored, settings.device_overlap_min_trips, primaries, skipped):
        session.add(DeviceOverlapNote(owner_id=vehicle.owner_id, vehicle_id=vehicle.id, built_at=now, **row))


def _trim(days, retired):
    if retired is None:
        return days
    return [row for row in days if row["day"] <= retired]


def _rebuild_vehicle(session, vehicle, sources, settings, latest, now, reason):
    owner_id = vehicle.owner_id
    readings = list(
        session.scalars(select(OdometerReading).where(OdometerReading.vehicle_id == vehicle.id))
    )
    trips = list(session.scalars(select(GpsTrip).where(GpsTrip.vehicle_id == vehicle.id)))
    seen = list(session.scalars(select(DeviceSeen).where(DeviceSeen.vehicle_id == vehicle.id)))
    stored_events = list(
        session.scalars(select(VehicleEvent).where(VehicleEvent.vehicle_id == vehicle.id))
    )
    active_resets = list(
        session.scalars(
            select(OdometerStepReset).where(
                OdometerStepReset.vehicle_id == vehicle.id, OdometerStepReset.removed_at.is_(None)
            )
        )
    )
    events = stored_events + [
        SimpleNamespace(
            id=None,
            vehicle_id=vehicle.id,
            kind="odometer_reset",
            effective_at=r.effective_at,
            note=r.note,
            new_energy_type=None,
            new_baseline_efficiency=None,
            new_efficiency_unit=None,
        )
        for r in active_resets
    ]
    retired = vehicle.retired_on
    today = now.date()
    readings = [r for r in readings if counted(r.recorded_at, retired, today)]
    trips = [t for t in trips if counted(t.started_at, retired, today)]
    seen = [d for d in seen if counted(d.seen_on, retired, today)]
    series = choose_series(readings)
    reading_reviews = list(
        session.scalars(
            select(OdometerReadingReview).where(OdometerReadingReview.vehicle_id == vehicle.id)
        )
    )
    trip_reviews = list(
        session.scalars(select(TripReview).where(TripReview.vehicle_id == vehicle.id))
    )
    overlaps = [
        o
        for o in session.scalars(select(TripOverlap).where(TripOverlap.vehicle_id == vehicle.id))
        if counted(o.started_at, retired, today)
    ]
    primaries = {
        p.source: p.device_id
        for p in session.scalars(select(TripPrimaryDevice).where(TripPrimaryDevice.vehicle_id == vehicle.id))
    }
    stored_trips = trips
    trips, copies, skipped = apply_primary_device(trips, overlaps, primaries, settings.trip_max_speed_kmh)
    trips = with_figure_reviews(
        trips, list(session.scalars(select(TripFigureReview).where(TripFigureReview.vehicle_id == vehicle.id)))
    )
    all_trips = trips
    trips, trip_results = check_trips(all_trips, settings, trip_reviews)
    trips = trips + copies
    used, reading_results = check_readings(
        readings, trips, sources, events, vehicle, settings, reading_reviews
    )
    steps = find_steps(
        [StepPoint(r.id, r.recorded_at, r.reading_km) for r in used if r.source == series],
        reset_times(stored_events),
        vehicle,
        settings,
    )
    recorded = {r.odometer_reading_id for r in active_resets}
    days, intervals = build_days(
        used, trips, sources, seen, events, vehicle, settings, (None, latest), series=series
    )
    mark_trip_days(days, intervals, trip_results)
    days = _trim(days, retired)
    current = build_eras(vehicle, events)[-1]
    proposal = propose_ratio(
        [r for r in days if current.start is None or r["day"] >= current.start.date()],
        settings,
        latest,
    )
    confirmation = session.scalars(
        select(SteadyRatioConfirmation).where(SteadyRatioConfirmation.vehicle_id == vehicle.id)
    ).first()
    _mark_settling(days, intervals, settings, now)
    applying = _store_steady(session, vehicle, proposal, confirmation, settings, latest, days, now)
    if applying:
        days, intervals = build_days(
            used,
            trips,
            sources,
            seen,
            events,
            vehicle,
            settings,
            (None, latest),
            steady_ratio=confirmation.ratio,
            series=series,
        )
        mark_trip_days(days, intervals, trip_results)
        days = _trim(days, retired)
        _mark_settling(days, intervals, settings, now)
    if any(r["state"] == "undecided" for r in trip_results):
        undecided = {r["gps_trip_id"] for r in trip_results if r["state"] == "undecided"}
        ratio = confirmation.ratio if applying else None
        with_run = build_days(
            used,
            trips + [t for t in all_trips if t.id in undecided],
            sources,
            seen,
            events,
            vehicle,
            settings,
            (None, latest),
            steady_ratio=ratio,
            series=series,
        )
        without_run = build_days(
            used, trips, sources, seen, events, vehicle, settings, (None, latest), steady_ratio=ratio, series=series
        )
        attach_day_figures(trip_results, *figure_views(with_run, without_run))
    session.execute(delete(TripResult).where(TripResult.vehicle_id == vehicle.id))
    for result in trip_results:
        session.add(TripResult(owner_id=owner_id, vehicle_id=vehicle.id, **result))
    set_apart_km(days, intervals, trips, sources)
    energy_events = list(
        session.scalars(select(EnergyEvent).where(EnergyEvent.vehicle_id == vehicle.id))
    )
    energy_events = [e for e in energy_events if counted(e.occurred_at, retired, today)]
    field_reviews = list(
        session.scalars(select(EnergyEventFieldReview).where(EnergyEventFieldReview.vehicle_id == vehicle.id))
    )
    energy_events = with_field_reviews(energy_events, field_reviews)
    _store_silence(session, vehicle, readings, all_trips, energy_events, now)
    _store_overlap_notes(session, vehicle, overlaps, stored_trips, primaries, skipped, settings, now)
    reviews = list(
        session.scalars(
            select(EnergyEventReview).where(EnergyEventReview.vehicle_id == vehicle.id)
        )
    )
    odometer_reviews = list(
        session.scalars(
            select(EnergyEventOdometerReview).where(EnergyEventOdometerReview.vehicle_id == vehicle.id)
        )
    )
    time_reviews = list(
        session.scalars(
            select(EnergyEventTimeReview).where(EnergyEventTimeReview.vehicle_id == vehicle.id)
        )
    )
    full_reviews = list(
        session.scalars(
            select(EnergyEventFullReview).where(EnergyEventFullReview.vehicle_id == vehicle.id)
        )
    )
    energy_events, time_fields = check_fill_times(energy_events, trips, time_reviews, settings)
    reference = references.current(session, vehicle.id)
    references.lapse_overdue(session, vehicle, reference, events, settings, now)
    windows, results, notices = build_energy(
        energy_events,
        reviews,
        used,
        events,
        vehicle,
        settings,
        latest,
        odometer_reviews,
        series,
        full_reviews,
        reference,
        time_meaning.spans_for(session, owner_id, energy_events),
    )
    reference_offer = propose_reference(
        windows, vehicle, settings, events, references.held_dates(session, vehicle, results, energy_events)
    )
    baseline_confirmation = session.scalars(
        select(BaselineConfirmation).where(BaselineConfirmation.vehicle_id == vehicle.id)
    ).first()
    for result in results:
        result.update(time_fields[result["energy_event_id"]])
    checked = baseline_check(windows, vehicle, settings, baseline_confirmation, events)
    session.execute(delete(BaselineCheck).where(BaselineCheck.vehicle_id == vehicle.id))
    session.add(
        BaselineCheck(
            owner_id=owner_id,
            vehicle_id=vehicle.id,
            state=checked["state"],
            own_efficiency=checked["own_efficiency"],
            model_efficiency=checked["model_efficiency"],
            efficiency_unit=checked["efficiency_unit"],
            worse_share=checked["worse_share"],
            windows_used=checked["windows_used"],
            measure_point=checked["measure_point"],
            computed_on=latest,
            confirmed_efficiency=baseline_confirmation.own_efficiency
            if baseline_confirmation is not None and checked["state"] == "confirmed"
            else None,
            confirmed_at=baseline_confirmation.confirmed_at
            if baseline_confirmation is not None and checked["state"] == "confirmed"
            else None,
        )
    )
    days = apply_overlay(days, windows, settings, hybrid=vehicle.energy_type == "hybrid")
    mark_baseline_changed(days, build_eras(vehicle, events), settings)
    mark_joined_days(days, used, reading_results, series)
    session.execute(
        delete(OdometerReadingResult).where(OdometerReadingResult.vehicle_id == vehicle.id)
    )
    session.execute(delete(OdometerStepResult).where(OdometerStepResult.vehicle_id == vehicle.id))
    for step in steps:
        state = "recorded" if step["odometer_reading_id"] in recorded else "open"
        session.add(OdometerStepResult(owner_id=owner_id, vehicle_id=vehicle.id, state=state, **step))
    for result in reading_results:
        session.add(OdometerReadingResult(owner_id=owner_id, vehicle_id=vehicle.id, **result))
    old_windows = _window_snapshot(session, vehicle.id)
    old = {
        row.day: _snapshot(row)
        for row in session.scalars(
            select(DailyReconciliation).where(DailyReconciliation.vehicle_id == vehicle.id)
        )
    }
    session.execute(delete(DailyReconciliation).where(DailyReconciliation.vehicle_id == vehicle.id))
    session.execute(
        delete(ReconciliationInterval).where(ReconciliationInterval.vehicle_id == vehicle.id)
    )
    session.execute(delete(EnergyEventResult).where(EnergyEventResult.vehicle_id == vehicle.id))
    session.execute(delete(EnergyNotice).where(EnergyNotice.vehicle_id == vehicle.id))
    session.execute(delete(EnergyWindow).where(EnergyWindow.vehicle_id == vehicle.id))
    window_ids = _store_energy(session, vehicle, windows, results, notices, old_windows, now)
    references.store_proposal(session, vehicle, reference_offer, window_ids, latest)
    interval_ids = []
    for interval in intervals:
        record = ReconciliationInterval(owner_id=owner_id, vehicle_id=vehicle.id, **interval)
        session.add(record)
        session.flush()
        interval_ids.append(record.id)
    for row in days:
        values = dict(row)
        index = values.pop("interval_index")
        window_index = values.pop("energy_window_index")
        view_state, view_problem = _distance_view(row["state"], row["problem"])
        current = {**row, "state": view_state, "problem": view_problem}
        revised_at = None
        count = 0
        previous = old.get(row["day"])
        if previous is not None:
            revised_at = previous["revised_at"]
            count = previous["revision_count"]
            if previous["state"] != "no_data" and not _unchanged(previous, current):
                session.add(
                    DayRevision(
                        owner_id=owner_id,
                        vehicle_id=vehicle.id,
                        day=row["day"],
                        revised_at=now,
                        reason=reason,
                        old_state=previous["state"],
                        new_state=view_state,
                        old_problem=previous["problem"],
                        new_problem=view_problem,
                        old_odo_km=previous["odo_km"],
                        new_odo_km=row["odo_km"],
                        old_gps_km=previous["gps_km"],
                        new_gps_km=row["gps_km"],
                        old_unexplained_km=previous["unexplained_km"],
                        new_unexplained_km=row["unexplained_km"],
                        old_trip_source=previous["trip_source"],
                        new_trip_source=row["trip_source"],
                    )
                )
                revised_at = now
                count += 1
        session.add(
            DailyReconciliation(
                owner_id=owner_id,
                vehicle_id=vehicle.id,
                interval_id=interval_ids[index] if index is not None else None,
                energy_window_id=window_ids.get(window_index),
                revised_at=revised_at,
                revision_count=count,
                **values,
            )
        )
    session.flush()
    return len(days)


def _day_states(session, owner_id):
    return {
        (row.vehicle_id, row.day): (row.state, row.problem)
        for row in session.scalars(
            select(DailyReconciliation).where(DailyReconciliation.owner_id == owner_id)
        )
    }


def _longest_counting_run(session, owner_id):
    rows = session.execute(
        select(DailyReconciliation.vehicle_id, DailyReconciliation.day)
        .where(
            DailyReconciliation.owner_id == owner_id,
            DailyReconciliation.counts_for_persistence.is_(True),
        )
        .order_by(DailyReconciliation.vehicle_id, DailyReconciliation.day)
    )
    longest = 0
    run = 0
    previous = None
    for vehicle_id, day in rows:
        if previous is not None and previous[0] == vehicle_id and (day - previous[1]).days == 1:
            run += 1
        else:
            run = 1
        longest = max(longest, run)
        previous = (vehicle_id, day)
    return longest


def _open_flag_count(session, owner_id):
    return len(
        list(
            session.scalars(
                select(Flag.id).where(Flag.owner_id == owner_id, Flag.status == "open")
            )
        )
    )


def _shape_flag(item, with_reason=False):
    shaped = {
        "vehicle_id": item["vehicle_id"],
        "registration": item["registration"],
        "kind": item["kind"],
        "first_as_of": item["first_as_of"].isoformat(),
        "last_as_of": item["last_as_of"].isoformat(),
    }
    if with_reason:
        shaped["reason"] = item["reason"]
    return shaped


def _mark_uploads(session, owner_id, vehicles, upload_id, largest_upload, now):
    if upload_id is not None:
        upload = session.get(Upload, upload_id)
        if upload is not None and upload.owner_id == owner_id:
            upload.rebuild_state = "done"
            upload.rebuilt_at = now
            upload.rebuild_error = None
    all_ids = set(session.scalars(select(Vehicle.id).where(Vehicle.owner_id == owner_id)))
    if largest_upload is None or {v.id for v in vehicles} != all_ids:
        return
    for upload in session.scalars(
        select(Upload).where(
            Upload.owner_id == owner_id,
            Upload.id <= largest_upload,
            Upload.rebuild_state.in_(("pending", "failed")),
        )
    ):
        upload.rebuild_state = "done"
        upload.rebuilt_at = now
        upload.rebuild_error = None


def rebuild_with_summary(
    session: Session,
    owner_id: int,
    vehicle_ids,
    from_day,
    now,
    reason: str,
    settings=None,
    dry_run=False,
    change_note=None,
    upload_id=None,
    commit=True,
) -> dict:
    settings = settings or load_settings(session, owner_id)
    largest_upload = session.scalar(
        select(func.max(Upload.id)).where(Upload.owner_id == owner_id)
    )
    sources = list(session.scalars(select(TripSource).where(TripSource.owner_id == owner_id)))
    latest = _owner_latest_day(session, owner_id, now.date())
    ids = set(vehicle_ids)
    ids |= _stale_vehicle_ids(session, owner_id, latest, ids)
    ids |= set(
        session.scalars(
            select(SteadyRatio.vehicle_id).where(
                SteadyRatio.owner_id == owner_id, SteadyRatio.status == "withheld_unit"
            )
        )
    )
    vehicles = list(
        session.scalars(
            select(Vehicle)
            .where(Vehicle.owner_id == owner_id, Vehicle.id.in_(ids))
            .order_by(Vehicle.id)
        )
    )
    before_days = _day_states(session, owner_id)
    open_before = _open_flag_count(session, owner_id)
    total = 0
    for vehicle in vehicles:
        total += _rebuild_vehicle(session, vehicle, sources, settings, latest, now, reason)
    session.flush()
    store_cross_car_notices(session, owner_id)
    fleet = run_fleet_pass(session, owner_id, settings, latest)
    run_peer_pass(session, owner_id, settings, latest, now)
    notice_open = any(
        n["kind"] == "notice" and n["day"] == latest and latest is not None
        for n in fleet["notices"]
    )
    diff = run_flag_pass(
        session, owner_id, settings, latest, now, reason, change_note, notice_open, fleet["notices"]
    )
    sync_hold_marks(session, owner_id, now.date())
    owner = session.get(Owner, owner_id)
    if owner is not None:
        owner.last_rebuilt_at = now
    if not dry_run:
        _mark_uploads(session, owner_id, vehicles, upload_id, largest_upload, now)
    after_days = _day_states(session, owner_id)
    days_changed = sum(
        1 for key, value in after_days.items() if key in before_days and before_days[key] != value
    )
    open_after = _open_flag_count(session, owner_id)
    warnings = []
    longest = _longest_counting_run(session, owner_id)
    if longest:
        if settings.persistence_days > longest:
            warnings.append(
                f"persistence_days is {settings.persistence_days} but the longest run of counting "
                f"days any car has in the data is {longest}, so no persistent flag can be raised"
            )
    if open_before > 0 and open_after == 0:
        warnings.append("these settings would clear every open flag")
    summary = {
        "flags_added": len(diff["added"]),
        "flags_withdrawn": len(diff["withdrawn"]),
        "flags_changed": len(diff["changed"]),
        "flags_reopened": sum(1 for i in diff["changed"] if i.get("reopened")),
        "added": [_shape_flag(i) for i in diff["added"]],
        "withdrawn": [_shape_flag(i, True) for i in diff["withdrawn"]],
        "notices_added": fleet["notices_added"],
        "notices_removed": fleet["notices_removed"],
        "days_changed": days_changed,
        "warnings": warnings,
    }
    if dry_run:
        session.rollback()
    elif commit:
        session.commit()
    return {"vehicles": len(vehicles), "days": total, "summary": summary}


def rebuild(
    session: Session,
    owner_id: int,
    vehicle_ids,
    from_day,
    now,
    reason: str,
    settings=None,
    dry_run=False,
    change_note=None,
    upload_id=None,
    commit=True,
) -> dict:
    result = rebuild_with_summary(
        session,
        owner_id,
        vehicle_ids,
        from_day,
        now,
        reason,
        settings,
        dry_run,
        change_note,
        upload_id,
        commit,
    )
    return {"vehicles": result["vehicles"], "days": result["days"]}
