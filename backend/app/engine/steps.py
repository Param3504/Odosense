from dataclasses import dataclass
from datetime import datetime

from app.engine.distance import step_distance


@dataclass(frozen=True)
class StepPoint:
    id: int
    recorded_at: datetime
    km: float


def find_steps(points, resets, vehicle, settings):
    ordered = sorted(points, key=lambda p: (p.recorded_at, p.id))
    found = []
    for i in range(1, len(ordered)):
        before, here = ordered[i - 1], ordered[i]
        kind, _ = step_distance(
            (before.recorded_at, before.km), (here.recorded_at, here.km), resets, vehicle, settings
        )
        if kind != "backward":
            continue
        later = ordered[i + 1 :]
        returned = any(p.km >= before.km for p in later)
        continued = any(p.km >= here.km for p in later)
        found.append(
            {
                "odometer_reading_id": here.id,
                "from_km": before.km,
                "to_km": here.km,
                "recorded_at": here.recorded_at,
                "previous_recorded_at": before.recorded_at,
                "continues": continued and not returned,
                "readings_since": len(later),
            }
        )
    return found
