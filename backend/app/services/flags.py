from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import delete, select

from app.engine.explain import flag_text
from app.engine.fleet import SOURCE_UNIT, build_fleet, build_peers, build_source_units
from app.engine.eras import CHANGE_KIND, build_eras, era_on
from app.engine.energy import reference_active
from app.engine.flagging import (
    HOLDABLE_KINDS,
    WATCH_KINDS,
    build_distance_flags,
    build_energy_flags,
    build_units,
    standby_notes,
    figure_after,
    growth_threshold,
    restrict,
)
from app.engine.money import efficiency_for, estimate, price_in_force
from app.models import (
    BaselineCheck,
    OwnReference,
    DailyReconciliation,
    DeviceSeen,
    EnergyEvent,
    EnergyEventResult,
    EnergyPrice,
    EnergyWindow,
    Flag,
    FleetNotice,
    OdometerStepResult,
    PeerComparison,
    ReconciliationInterval,
    StandbyNote,
    SteadyRatio,
    Vehicle,
    VehicleEvent,
)
from app.services import flag_history
from app.services.checked import checked_figure, figure_unit

WITHHELD_UNIT = "withheld_unit"

NOT_REOPENED = ("merged", "reviewed")

FROZEN_TEXT = (
    " This flag was checked and has since grown, so it is frozen as it was:"
    " later changes in the data do not withdraw it."
)

COMPARED = (
    "first_as_of",
    "last_as_of",
    "window_start",
    "window_end",
    "unexplained_km",
    "unexplained_energy",
    "energy_unit",
    "evidence_days",
    "evidence_windows",
    "evidence_events",
    "facts",
    "explanation",
    "status",
    "suppressed_by_notice",
    "held_state",
    "tier",
    "promotion_reason",
    "estimated_value",
    "value_currency",
    "value_basis",
)


def run_fleet_pass(session, owner_id, settings, latest_day):
    rows = list(
        session.scalars(select(DailyReconciliation).where(DailyReconciliation.owner_id == owner_id))
    )
    old = {
        (n.day, n.problem, n.kind, n.cars_key)
        for n in session.scalars(select(FleetNotice).where(FleetNotice.owner_id == owner_id))
        if n.problem != SOURCE_UNIT
    }
    notices, holds = build_fleet(rows, settings, latest_day)
    for row in rows:
        row.fleet_hold = holds.get((row.vehicle_id, row.day))
    live = {
        v.id
        for v in session.scalars(
            select(Vehicle).where(Vehicle.owner_id == owner_id, Vehicle.retired_on.is_(None))
        )
    }
    units = build_source_units(rows, live, settings, latest_day)
    session.execute(delete(FleetNotice).where(FleetNotice.owner_id == owner_id))
    for notice in notices + units:
        session.add(FleetNotice(owner_id=owner_id, **notice))
    withheld = {
        vehicle_id
        for notice in units
        if not notice["car_checks"][0]["per_car"]
        for vehicle_id in notice["vehicle_ids"]
    }
    if withheld:
        for stored in session.scalars(
            select(SteadyRatio).where(
                SteadyRatio.owner_id == owner_id,
                SteadyRatio.vehicle_id.in_(withheld),
                SteadyRatio.confirmed_ratio.is_(None),
            )
        ):
            stored.status = WITHHELD_UNIT
            stored.proposed_ratio = None
            stored.proposed_ignored_km_week = None
    session.flush()
    new = {(n["day"], n["problem"], n["kind"], n["cars_key"]) for n in notices}
    return {
        "notices_added": len(new - old),
        "notices_removed": len(old - new),
        "notices": notices + units,
    }


def run_peer_pass(session, owner_id, settings, latest_day, now):
    rows = list(
        session.scalars(select(DailyReconciliation).where(DailyReconciliation.owner_id == owner_id))
    )
    live = {
        v.id
        for v in session.scalars(
            select(Vehicle).where(Vehicle.owner_id == owner_id, Vehicle.retired_on.is_(None))
        )
    }
    entries = build_peers(rows, live, settings, latest_day)
    session.execute(delete(PeerComparison).where(PeerComparison.owner_id == owner_id))
    for entry in entries:
        values = {k: v for k, v in entry.items()}
        session.add(PeerComparison(owner_id=owner_id, computed_on=now.date(), **values))
    session.flush()


def _overlaps(first_a, last_a, first_b, last_b, close_days):
    gap = timedelta(days=int(close_days))
    return first_a <= last_b + gap and first_b <= last_a + gap


def _retired_prefix(facts):
    retired = facts.get("car_retired")
    return f"Car retired on {retired}. " if retired else ""


def _episode_values(episode):
    return {
        "first_as_of": episode["first_as_of"],
        "last_as_of": episode["last_as_of"],
        "window_start": episode["window_start"],
        "window_end": episode["window_end"],
        "unexplained_km": episode["unexplained_km"],
        "unexplained_energy": episode["unexplained_energy"],
        "energy_unit": episode["energy_unit"],
        "evidence_days": [d.isoformat() for d in episode["evidence_days"]],
        "evidence_windows": list(episode["evidence_windows"]),
        "evidence_events": list(episode["evidence_events"]),
        "facts": episode["facts"],
        "explanation": _retired_prefix(episode["facts"]) + flag_text(episode["code"], episode["facts"]),
        "status": episode["status"],
        "suppressed_by_notice": episode["suppressed_by_notice"],
        "held_state": episode["held_state"],
        "estimated_value": episode["facts"].get("estimated_value"),
        "value_currency": episode["facts"].get("currency"),
        "value_basis": episode["facts"].get("value_basis"),
    }


def _tier_values(episode, flag, now):
    if episode["kind"] not in WATCH_KINDS:
        return {"tier": "flag", "promoted_at": None, "promotion_reason": None}
    facts = episode["facts"]
    if flag is not None and flag.tier == "flag":
        old = flag.facts or {}
        facts["tier"] = "flag"
        facts["promotion_reason"] = flag.promotion_reason
        facts["promotion_days"] = old.get("promotion_days", facts.get("promotion_days"))
        return {"tier": "flag", "promoted_at": flag.promoted_at, "promotion_reason": flag.promotion_reason}
    if episode["tier"] == "flag":
        return {"tier": "flag", "promoted_at": now, "promotion_reason": episode["promotion_reason"]}
    return {"tier": "watch", "promoted_at": None, "promotion_reason": None}


def _vehicle_inputs(session, vehicle):
    rows = list(
        session.scalars(
            select(DailyReconciliation)
            .where(DailyReconciliation.vehicle_id == vehicle.id)
            .order_by(DailyReconciliation.day)
        )
    )
    intervals = list(
        session.scalars(
            select(ReconciliationInterval).where(ReconciliationInterval.vehicle_id == vehicle.id)
        )
    )
    windows = list(session.scalars(select(EnergyWindow).where(EnergyWindow.vehicle_id == vehicle.id)))
    results = []
    pairs = session.execute(
        select(EnergyEventResult, EnergyEvent.occurred_at)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventResult.energy_event_id)
        .where(EnergyEventResult.vehicle_id == vehicle.id)
    )
    for result, occurred_at in pairs:
        results.append(
            SimpleNamespace(
                energy_event_id=result.energy_event_id,
                occurred_at=result.time_used_at or occurred_at,
                held=result.held,
                held_reason=result.held_reason,
                no_distance=result.no_distance,
                quantity_used=result.quantity_used,
                unit=result.unit,
                reviewed=result.reviewed,
                window_id=result.window_id,
                capacity_effective_qty=result.capacity_effective_qty,
            )
        )
    heartbeat = (
        session.scalars(select(DeviceSeen.id).where(DeviceSeen.vehicle_id == vehicle.id)).first()
        is not None
    )
    stored = session.scalars(select(SteadyRatio).where(SteadyRatio.vehicle_id == vehicle.id)).first()
    steady = None
    if stored is not None:
        steady = {
            "status": stored.status,
            "proposed_ratio": stored.proposed_ratio,
            "days_used": stored.days_used,
            "confirmed_ratio": stored.confirmed_ratio,
            "ignored_km_week": stored.ignored_km_week,
            "proposed_ignored_km_week": stored.proposed_ignored_km_week,
            "review_state": stored.review_state,
            "applying": stored.applying,
            "lapses_on": stored.lapses_on.isoformat() if stored.lapses_on else None,
        }
    return rows, intervals, windows, results, heartbeat, steady


def held_checks(notices):
    result = {}
    for notice in notices:
        if notice["kind"] != "notice" or notice["problem"] == SOURCE_UNIT:
            continue
        for entry in notice["car_checks"]:
            result.setdefault(entry["vehicle_id"], {})[notice["day"]] = entry
    return result


def _held_facts(episode, checks, settings):
    held = [checks[d] for d in sorted(episode["evidence_days"]) if d in checks]
    if not held:
        return
    usual = [e["usual_day_km"] for e in held if e["usual_day_km"] is not None]
    episode["facts"].update(
        held_days=len(held),
        held_high_days=sum(1 for e in held if e["high"]),
        usual_day_km=usual[-1] if usual else None,
        held_odo_multiple=settings.held_odo_multiple,
    )


def _building_gap(episodes):
    watches = [e for e in episodes if e["kind"] == "distance_cumulative" and e.get("tier") == "watch"]
    for episode in episodes:
        if episode["kind"] != "distance_persistent" or not episode["suppressed_by_notice"]:
            continue
        km = [
            w["facts"].get("running_km")
            for w in watches
            if w["first_as_of"] <= episode["last_as_of"] and episode["first_as_of"] <= w["last_as_of"]
        ]
        km = [k for k in km if k]
        if km:
            episode["facts"]["building_gap_km"] = max(km)


def _long_running(facts, settings):
    days = facts.get("calendar_days")
    if days is None:
        return
    facts["weeks_building"] = days // 7
    facts["long_running"] = days >= settings.watch_promote_days


def _episodes_for(vehicle, inputs, settings, latest_day, notice_open, checks=None, step_days=()):
    rows, intervals, windows, results, heartbeat, steady = inputs
    units = build_units(rows, intervals)
    episodes = build_distance_flags(units, settings, latest_day, heartbeat, steady=steady)
    if any(u["held"] and u["counting"] for u in units):
        shadow = build_distance_flags(
            units, settings, latest_day, heartbeat, shadow=True, steady=steady
        )
        for episode in shadow:
            if episode["kind"] not in HOLDABLE_KINDS:
                continue
            twin = any(
                real["kind"] == episode["kind"]
                and _overlaps(
                    episode["first_as_of"],
                    episode["last_as_of"],
                    real["first_as_of"],
                    real["last_as_of"],
                    settings.episode_close_days,
                )
                for real in episodes
            )
            if twin:
                continue
            held_days = {u["day"] for u in units if u["held"]}
            if not held_days & set(episode["evidence_days"]) and not any(
                episode["first_as_of"] <= day <= episode["last_as_of"] for day in held_days
            ):
                continue
            episode["suppressed_by_notice"] = True
            episode["held_state"] = "held" if notice_open else "held_ended"
            episode["facts"]["held"] = True
            if episode["kind"] in ("distance_persistent", "distance_cumulative"):
                _held_facts(episode, (checks or {}).get(vehicle.id, {}), settings)
            episodes.append(episode)
    _building_gap(episodes)
    for episode in episodes:
        if episode["kind"] == "odometer_problem":
            episode["facts"]["step_continues"] = any(d in step_days for d in episode["evidence_days"])
    if vehicle.energy_type != "hybrid":
        changed = {r.day for r in rows if getattr(r, "reason", None) == "baseline_changed"}
        judged = [w for w in windows if w.close_day not in changed]
        episodes += build_energy_flags(judged, results, settings, latest_day)
    retired = getattr(vehicle, "retired_on", None)
    if retired is not None:
        for episode in episodes:
            episode["status"] = "ended"
            episode["facts"]["car_retired"] = retired.isoformat()
    return episodes, results


def _snapshot(flag):
    return {
        "id": flag.id,
        "vehicle_id": flag.vehicle_id,
        "kind": flag.kind,
        "first_as_of": flag.first_as_of,
        "last_as_of": flag.last_as_of,
    }


def _unit_of(flag):
    return flag.energy_unit


def _match(
    session, owner_id, vehicle, episodes, results, settings, now, reason, change_note, diff, valuer=None
):
    everything = list(
        session.scalars(
            select(Flag)
            .where(Flag.vehicle_id == vehicle.id, Flag.status != "withdrawn")
            .order_by(Flag.first_as_of, Flag.id)
        )
    )
    successors = set(
        session.scalars(
            select(Flag.follows_flag_id).where(
                Flag.vehicle_id == vehicle.id, Flag.follows_flag_id.is_not(None)
            )
        )
    )
    frozen = [f for f in everything if f.id in successors]
    old = [f for f in everything if f.id not in successors]
    close = settings.episode_close_days
    gone = list(
        session.scalars(
            select(Flag)
            .where(
                Flag.vehicle_id == vehicle.id,
                Flag.status == "withdrawn",
                Flag.withdrawn_reason.not_in(NOT_REOPENED),
            )
            .order_by(Flag.withdrawn_at.desc(), Flag.id.desc())
        )
    )
    reopened = set()

    def floor_for(episode):
        floors = [
            f.checked_through
            for f in frozen
            if f.kind == episode["kind"]
            and (f.facts or {}).get("subject") == episode["subject"]
            and f.checked_through is not None
            and _overlaps(
                episode["first_as_of"], episode["last_as_of"], f.first_as_of, f.last_as_of, close
            )
        ]
        return max(floors) if floors else None

    def valued(episode):
        if valuer is not None:
            episode["facts"].update(valuer(episode) or {})
        return episode

    prepared = []
    for episode in episodes:
        floor = floor_for(episode)
        if floor is not None:
            episode = restrict(episode, floor)
            if episode is None:
                continue
        prepared.append(valued(episode))

    taken = {}
    pairing = []
    for episode in sorted(prepared, key=lambda e: (e["kind"], e["first_as_of"])):
        chosen = None
        for flag in old:
            if flag.id in taken or flag.kind != episode["kind"]:
                continue
            if (flag.facts or {}).get("subject") != episode["subject"]:
                continue
            if _overlaps(
                episode["first_as_of"], episode["last_as_of"], flag.first_as_of, flag.last_as_of, close
            ):
                chosen = flag
                break
        if chosen is None:
            for flag in gone:
                if flag.id in taken or flag.kind != episode["kind"]:
                    continue
                if (flag.facts or {}).get("subject") != episode["subject"]:
                    continue
                if _overlaps(
                    episode["first_as_of"], episode["last_as_of"], flag.first_as_of, flag.last_as_of, close
                ):
                    chosen = flag
                    reopened.add(flag.id)
                    break
        if chosen is not None:
            taken[chosen.id] = episode
        pairing.append((episode, chosen))

    for episode, flag in pairing:
        tier = _tier_values(episode, flag, now)
        if tier["tier"] == "watch":
            _long_running(episode["facts"], settings)
        values = _episode_values(episode)
        values.update(tier)
        if flag is not None and flag.id in reopened:
            flag_history.record(
                session, owner_id, flag.id, "raised_again", now, flag.withdrawn_reason, flag.withdrawn_note
            )
            diff["changed"].append({**_snapshot(flag), "reopened": True})
            flag.status = "ended"
            flag.withdrawn_at = None
            flag.withdrawn_reason = None
            flag.withdrawn_note = None
            flag.superseded_by_id = None
            flag.updated_at = now
        if flag is None:
            record = Flag(
                owner_id=owner_id,
                vehicle_id=vehicle.id,
                kind=episode["kind"],
                code=episode["code"],
                raised_at=now,
                updated_at=now,
                **values,
            )
            session.add(record)
            session.flush()
            flag_history.record(session, owner_id, record.id, "raised", now)
            diff["added"].append(_snapshot(record))
            continue
        if flag.checked_at is not None and flag.checked_through is not None and episode["figures"]:
            checked = checked_figure(flag)
            after = figure_after(episode, flag.checked_through)
            if checked is not None and after >= growth_threshold(
                episode["kind"], checked, settings, _unit_of(flag)
            ):
                follow = restrict(episode, flag.checked_through)
                if follow is not None:
                    follow = valued(follow)
                    follow_tier = _tier_values(follow, flag, now)
                    if follow_tier["tier"] == "watch":
                        _long_running(follow["facts"], settings)
                    follow_values = _episode_values(follow)
                    follow_values.update(follow_tier)
                    flag.status = "ended"
                    flag.updated_at = now
                    flag.explanation += FROZEN_TEXT
                    record = Flag(
                        owner_id=owner_id,
                        vehicle_id=vehicle.id,
                        kind=episode["kind"],
                        code=episode["code"],
                        raised_at=now,
                        updated_at=now,
                        follows_flag_id=flag.id,
                        **follow_values,
                    )
                    session.add(record)
                    session.flush()
                    flag_history.record(session, owner_id, record.id, "raised", now)
                    diff["added"].append(_snapshot(record))
                    if flag.id not in reopened:
                        diff["changed"].append(_snapshot(flag))
                    continue
        if flag.checked_at is not None and flag.status == "open" and values["status"] == "open":
            checked = checked_figure(flag)
            if checked is not None and episode["figures"] and flag.checked_through is not None:
                flag.since_check_value = round(figure_after(episode, flag.checked_through), 2)
                flag.since_check_unit = figure_unit(flag)
            else:
                flag.since_check_value = None
                flag.since_check_unit = None
        changed = any(getattr(flag, key) != values[key] for key in COMPARED)
        if changed:
            before = _snapshot(flag)
            for key, value in values.items():
                setattr(flag, key, value)
            flag.updated_at = now
            if flag.id not in reopened:
                diff["changed"].append(before)

    reviewed = {r.energy_event_id for r in results if r.reviewed is not None}
    for flag in old:
        if flag.id in taken:
            continue
        superseder = None
        for other_id, episode in taken.items():
            if episode["kind"] == flag.kind and episode["subject"] == (flag.facts or {}).get("subject"):
                if _overlaps(
                    episode["first_as_of"],
                    episode["last_as_of"],
                    flag.first_as_of,
                    flag.last_as_of,
                    close,
                ):
                    superseder = other_id
                    break
        if flag.kind == "energy_event_held" and (flag.facts or {}).get("event_id") in reviewed:
            why = "reviewed"
        elif superseder is not None:
            why = "merged"
            flag.superseded_by_id = superseder
        else:
            why = reason
        flag.status = "withdrawn"
        flag.withdrawn_at = now
        flag.withdrawn_reason = why
        flag.withdrawn_note = change_note
        flag.updated_at = now
        flag_history.record(session, owner_id, flag.id, "withdrawn", now, why, change_note)
        diff["withdrawn"].append({**_snapshot(flag), "reason": why})


def _valuer(session, vehicle, settings, prices):
    if not prices or vehicle.energy_type == "hybrid":
        return None
    check = session.scalars(select(BaselineCheck).where(BaselineCheck.vehicle_id == vehicle.id)).first()
    changes = list(
        session.scalars(
            select(VehicleEvent).where(
                VehicleEvent.vehicle_id == vehicle.id, VehicleEvent.kind == CHANGE_KIND
            )
        )
    )
    eras = build_eras(vehicle, changes)
    reference = session.scalars(select(OwnReference).where(OwnReference.vehicle_id == vehicle.id)).first()

    def value(episode):
        if episode["facts"].get("value_withheld"):
            return None
        era = era_on(eras, episode["last_as_of"])
        current = era is eras[-1]
        efficiency = efficiency_for(
            era,
            check if current else None,
            settings,
            reference if current and reference_active(reference, era) else None,
        )
        price = price_in_force(prices, era.energy_type, episode["last_as_of"])
        return estimate(episode, era.energy_type, price, efficiency, settings)

    return value


UNIT_KINDS = ("distance_persistent", "distance_cumulative")


def unit_stamps(notices):
    stamps = {}
    for notice in notices or []:
        if notice["problem"] != SOURCE_UNIT:
            continue
        first = notice["car_checks"][0]
        for entry in notice["car_checks"]:
            ratio = entry["ratio"] if first["per_car"] else first["source_ratio"]
            stamps[entry["vehicle_id"]] = {
                "source_unit": {
                    "text": notice["message"],
                    "source": first["source"],
                    "label": first["label"],
                    "ratio": ratio,
                    "percent": round(entry["ratio"] * 100) if first["per_car"] else first["percent"],
                    "per_car": first["per_car"],
                },
                "withhold": not first["per_car"],
            }
    return stamps


def stamp_unit(episodes, stamp):
    if stamp is None:
        return
    for episode in episodes:
        if episode["kind"] not in UNIT_KINDS:
            continue
        episode["facts"]["source_unit"] = stamp["source_unit"]
        if stamp["withhold"]:
            episode["facts"]["value_withheld"] = SOURCE_UNIT


def run_flag_pass(
    session, owner_id, settings, latest_day, now, reason, change_note, notice_open, notices=None
):
    checks = held_checks(notices or [])
    stamps = unit_stamps(notices)
    vehicles = list(
        session.scalars(select(Vehicle).where(Vehicle.owner_id == owner_id).order_by(Vehicle.id))
    )
    diff = {"added": [], "withdrawn": [], "changed": []}
    prices = [
        {
            "energy_type": p.energy_type,
            "unit": p.unit,
            "price_per_unit": p.price_per_unit,
            "currency": p.currency,
            "effective_from": p.effective_from,
        }
        for p in session.scalars(select(EnergyPrice).where(EnergyPrice.owner_id == owner_id))
    ]
    for vehicle in vehicles:
        inputs = _vehicle_inputs(session, vehicle)
        step_days = {
            r.recorded_at.date()
            for r in session.scalars(
                select(OdometerStepResult).where(
                    OdometerStepResult.vehicle_id == vehicle.id,
                    OdometerStepResult.state == "open",
                    OdometerStepResult.continues.is_(True),
                )
            )
        }
        episodes, results = _episodes_for(
            vehicle, inputs, settings, latest_day, notice_open, checks, step_days
        )
        stamp_unit(episodes, stamps.get(vehicle.id))
        session.execute(delete(StandbyNote).where(StandbyNote.vehicle_id == vehicle.id))
        if vehicle.energy_type != "hybrid":
            for note in standby_notes(results, settings):
                session.add(StandbyNote(owner_id=owner_id, vehicle_id=vehicle.id, **note))
        _match(
            session,
            owner_id,
            vehicle,
            episodes,
            results,
            settings,
            now,
            reason,
            change_note,
            diff,
            _valuer(session, vehicle, settings, prices),
        )
    session.flush()
    registrations = {v.id: v.registration for v in vehicles}
    for key in ("added", "withdrawn", "changed"):
        for item in diff[key]:
            item["registration"] = registrations[item["vehicle_id"]]
    return diff
