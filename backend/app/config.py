from dataclasses import dataclass, fields

from sqlalchemy.orm import Session


@dataclass(frozen=True)
class Settings:
    max_vehicles: float = 10
    tol_abs_km: float = 5
    tol_pct: float = 0.10
    persistence_days: float = 3
    window_days: float = 7
    cum_pct: float = 0.05
    cum_min_km: float = 20
    lean_share: float = 0.6
    lean_min_km: float = 1.0
    offline_flag_days: float = 2
    stall_km: float = 0.5
    calibration_days: float = 14
    baseline_lag_days: float = 7
    energy_tol_pct: float = 0.15
    energy_min_litre: float = 2
    energy_min_kg: float = 1.5
    energy_min_kwh: float = 5
    energy_persistence_windows: float = 2
    energy_zero_km: float = 1.0
    own_history_windows: float = 3
    ev_wall_loss: float = 0.12
    fleet_notice_share: float = 0.6
    fleet_notice_min_cars: float = 3
    max_daily_km: float = 1500
    energy_open_days: float = 14
    energy_dup_minutes: float = 30
    energy_net_pct: float = 0.25


SETTING_KEYS = tuple(f.name for f in fields(Settings))


def load_settings(session: Session, owner_id: int) -> Settings:
    return Settings()
