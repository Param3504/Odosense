from dataclasses import dataclass
from datetime import date, datetime

CHANGE_KIND = "energy_type_change"


@dataclass(frozen=True)
class Era:
    start: datetime | None
    energy_type: str
    baseline_efficiency: float | None
    efficiency_unit: str


def build_eras(vehicle, vehicle_events) -> list[Era]:
    eras = [
        Era(None, vehicle.energy_type, vehicle.baseline_efficiency, vehicle.efficiency_unit)
    ]
    changes = sorted(
        (e for e in vehicle_events if getattr(e, "kind", None) == CHANGE_KIND and e.new_energy_type),
        key=lambda e: e.effective_at,
    )
    for event in changes:
        eras.append(
            Era(
                event.effective_at,
                event.new_energy_type,
                event.new_baseline_efficiency,
                event.new_efficiency_unit,
            )
        )
    return eras


def era_at(eras: list[Era], moment: datetime) -> Era:
    found = eras[0]
    for era in eras[1:]:
        if era.start <= moment:
            found = era
    return found


def era_on(eras: list[Era], day: date) -> Era:
    found = eras[0]
    for era in eras[1:]:
        if era.start.date() <= day:
            found = era
    return found


def era_index(eras: list[Era], moment: datetime) -> int:
    found = 0
    for index, era in enumerate(eras[1:], start=1):
        if era.start <= moment:
            found = index
    return found


def mark_baseline_changed(days, eras, settings):
    span = int(settings.settling_days + settings.window_days)
    for era in eras[1:]:
        first = era.start.date()
        for row in days:
            if 0 <= (row["day"] - first).days <= span:
                row["reason"] = "baseline_changed"
