"""Feature engineering — the single source of truth used by BOTH the live worker/API and training.

Every feature is something we can actually observe at prediction time from the TTC feeds, the static
schedule, or aggregates of *past* actual arrivals. Weather and traffic were deliberately left out: no
free, reliable, historical-and-realtime source was available, and features that are missing at serving
time hurt more than they help.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from app.gtfs.cache import TripPlan
from app.timeutil import day_type, service_time_to_utc, to_local

FEATURE_NAMES: list[str] = [
    "dist_remaining_m",       # along-route distance from vehicle to target stop
    "stops_remaining",        # number of scheduled stops between vehicle and target
    "official_eta_s",         # TTC's own estimate, seconds from now (available live -> fair input)
    "scheduled_remaining_s",  # schedule's travel time from vehicle's position to the target
    "schedule_deviation_s",   # how late (+) / early (-) the vehicle currently is vs schedule
    "speed_now_mps",          # instantaneous speed reported by the vehicle
    "speed_recent_mps",       # along-route speed over the last ~5 minutes
    "is_stopped",             # 1 if the vehicle is (near) stationary
    "obs_age_s",              # staleness of the latest GPS fix
    "hour_sin", "hour_cos",   # time of day, cyclic
    "dow",                    # day of week (0=Mon)
    "is_weekend",
    "hist_delay_target_s",    # median historical delay at the target stop for this hour/day-type
    "hist_speed_mps",         # median historical route speed for this hour/day-type/direction
    "direction_id",
]

DEFAULT_SPEED_MPS = 4.0  # cold-start fallback only (~14 km/h incl. dwell); replaced by history once available


@dataclass
class VehicleState:
    vehicle_id: str
    trip_id: str | None
    service_date: date | None
    lat: float
    lon: float
    dist_along_m: float | None
    speed_mps: float | None
    recent_speed_mps: float | None
    current_stop_sequence: int | None
    current_status: str | None
    observed_at: datetime
    bearing: float | None = None


class StatsSource:
    """Protocol-ish base; see app.ml.stats.StatsLookup."""

    def delay(self, route_id, direction_id, stop_id, day_type, hour) -> float | None:  # pragma: no cover
        return None

    def speed(self, route_id, direction_id, day_type, hour) -> float | None:  # pragma: no cover
        return None


def _f(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    return None if math.isnan(v) or math.isinf(v) else v


def compute_features(
    *,
    at: datetime,
    vehicle: VehicleState,
    plan: TripPlan,
    target_idx: int,
    service_date: date,
    official_arrival: datetime | None,
    stats: StatsSource,
) -> tuple[dict, dict]:
    """Return (features, extras). Missing values are None (JSON-safe; NaN for the model)."""
    target_dist = plan.dists[target_idx] if plan.has_dists else float("nan")
    dist_remaining = (
        target_dist - vehicle.dist_along_m if vehicle.dist_along_m is not None else float("nan")
    )
    cur_idx = plan.index_of(vehicle.current_stop_sequence) if vehicle.current_stop_sequence is not None else None
    stops_remaining = (target_idx - cur_idx) if cur_idx is not None else None

    sched_target_secs = float(plan.arr_secs[target_idx])
    sched_now_secs = plan.scheduled_secs_at(vehicle.dist_along_m, cur_idx)
    scheduled_arrival = service_time_to_utc(service_date, sched_target_secs)
    if sched_now_secs is not None:
        sched_at_vehicle = service_time_to_utc(service_date, sched_now_secs)
        schedule_deviation_s = (vehicle.observed_at - sched_at_vehicle).total_seconds()
        scheduled_remaining_s = sched_target_secs - sched_now_secs
    else:
        schedule_deviation_s = scheduled_remaining_s = None

    local = to_local(at)
    hour_frac = local.hour + local.minute / 60.0
    dtype = day_type(local)
    hist_delay = stats.delay(plan.route_id, plan.direction_id, plan.stop_ids[target_idx], dtype, local.hour)
    hist_speed = stats.speed(plan.route_id, plan.direction_id, dtype, local.hour)
    speed_now = vehicle.speed_mps

    features = {
        "dist_remaining_m": _f(dist_remaining),
        "stops_remaining": _f(stops_remaining),
        "official_eta_s": _f((official_arrival - at).total_seconds()) if official_arrival else None,
        "scheduled_remaining_s": _f(scheduled_remaining_s),
        "schedule_deviation_s": _f(schedule_deviation_s),
        "speed_now_mps": _f(speed_now),
        "speed_recent_mps": _f(vehicle.recent_speed_mps),
        "is_stopped": (1.0 if (speed_now is not None and speed_now < 0.5) or vehicle.current_status == "STOPPED_AT" else 0.0),
        "obs_age_s": _f((at - vehicle.observed_at).total_seconds()),
        "hour_sin": math.sin(2 * math.pi * hour_frac / 24),
        "hour_cos": math.cos(2 * math.pi * hour_frac / 24),
        "dow": float(local.weekday()),
        "is_weekend": 1.0 if local.weekday() >= 5 else 0.0,
        "hist_delay_target_s": _f(hist_delay),
        "hist_speed_mps": _f(hist_speed),
        "direction_id": float(plan.direction_id),
    }

    # Physics-style baseline: remaining distance / expected speed, measured from the GPS fix time.
    baseline_arrival = None
    if features["dist_remaining_m"] is not None:
        speed = hist_speed or (vehicle.recent_speed_mps if (vehicle.recent_speed_mps or 0) > 0.5 else None) or DEFAULT_SPEED_MPS
        baseline_arrival = max(at, vehicle.observed_at + timedelta(seconds=max(dist_remaining, 0.0) / speed))

    return features, {"scheduled_arrival": scheduled_arrival, "baseline_arrival": baseline_arrival}


def features_frame(rows: list[dict] | pd.Series) -> pd.DataFrame:
    """Rows of feature dicts -> float DataFrame with stable column order (None -> NaN)."""
    df = pd.DataFrame(list(rows), columns=FEATURE_NAMES)
    return df.apply(pd.to_numeric, errors="coerce").astype(np.float64)
