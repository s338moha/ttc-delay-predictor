"""Ground truth: inferring *actual* arrival times from vehicle positions.

Why inference? TTC's TripUpdates feed only contains *future* stops; a stop disappears once passed,
and there is no published record of actual arrivals. Scheduled times are never used as actuals.

Method (per finished trip instance = trip_id + service_date):
1. Every GPS fix was projected onto the trip's GTFS shape at ingest time -> distance along route (m).
2. Distances are made monotone (running max) so GPS jitter backwards cannot create false arrivals.
3. A vehicle "arrives" at a stop when it first comes within ARRIVAL_RADIUS_M of the stop's
   `shape_dist_traveled`. That moment is linearly interpolated between the two fixes bracketing it.
4. Confidence is graded by the time gap between those bracketing fixes:
   <=45s high, <=90s medium, <=180s low; larger gaps are discarded. Evaluation uses high+medium only.

Known limitations (documented in the README): interpolation assumes constant speed between fixes, so
a vehicle that stops at a red light just before the stop may be credited a few seconds early; stops
already passed when tracking began, and short-turned / detoured segments, produce no actuals.
"""
from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.gtfs.cache import StaticCache, TripPlan
from app.models import ActualArrival, TripProcessing
from app.timeutil import from_epoch, service_time_to_utc

log = logging.getLogger(__name__)

ARRIVAL_RADIUS_M = 20.0
CONFIDENCE_BANDS = ((45.0, "high"), (90.0, "medium"), (180.0, "low"))
METHOD = "gps_interpolated"


@dataclass(frozen=True)
class ArrivalEstimate:
    stop_index: int
    arrival_epoch: float
    confidence: str
    gap_s: float


def _confidence(gap_s: float) -> str | None:
    for limit, label in CONFIDENCE_BANDS:
        if gap_s <= limit:
            return label
    return None


def infer_trip_arrivals(times_epoch: np.ndarray, dists_m: np.ndarray, plan: TripPlan) -> list[ArrivalEstimate]:
    t = np.asarray(times_epoch, dtype=float)
    d = np.asarray(dists_m, dtype=float)
    ok = ~np.isnan(d)
    t, d = t[ok], d[ok]
    if len(t) < 2 or not plan.has_dists:
        return []
    order = np.argsort(t, kind="stable")
    t, d = t[order], np.maximum.accumulate(d[order])
    out: list[ArrivalEstimate] = []
    for i, stop_dist in enumerate(plan.dists):
        target = stop_dist - ARRIVAL_RADIUS_M
        if target <= d[0]:
            continue  # already at/past this stop when first observed: arrival time unknown
        if target > d[-1]:
            break  # never reached (trip ended, short-turned, or tracking lost)
        j = int(np.searchsorted(d, target, side="left"))
        d0, d1, t0, t1 = d[j - 1], d[j], t[j - 1], t[j]
        frac = (target - d0) / (d1 - d0) if d1 > d0 else 1.0
        gap = t1 - t0
        conf = _confidence(gap)
        if conf is None:
            continue
        out.append(ArrivalEstimate(i, float(t0 + frac * gap), conf, float(gap)))
    return out


_FINISHED_TRIPS_SQL = text(
    """
    SELECT vp.trip_id, vp.service_date, count(*) AS n
    FROM vehicle_positions vp
    WHERE vp.observed_at > :since
      AND vp.trip_id IS NOT NULL AND vp.service_date IS NOT NULL
      AND vp.route_id = ANY(:rids)
      AND NOT EXISTS (
          SELECT 1 FROM trip_processing tp
          WHERE tp.trip_id = vp.trip_id AND tp.service_date = vp.service_date)
    GROUP BY vp.trip_id, vp.service_date
    HAVING max(vp.observed_at) < :cutoff
    LIMIT :limit
    """
)

_TRIP_POSITIONS_SQL = text(
    """
    SELECT extract(epoch FROM observed_at) AS epoch_s, dist_along_m, vehicle_id
    FROM vehicle_positions
    WHERE trip_id = :trip_id AND service_date = :service_date
    ORDER BY observed_at
    """
)

_FILL_SNAPSHOTS_SQL = text(
    """
    UPDATE prediction_snapshots ps
    SET actual_arrival = aa.actual_arrival, actual_confidence = aa.confidence
    FROM actual_arrivals aa
    WHERE ps.actual_arrival IS NULL
      AND aa.created_at > :since
      AND aa.trip_id = ps.trip_id AND aa.service_date = ps.service_date
      AND aa.stop_sequence = ps.stop_sequence
    """
)


def process_finished_trips(
    session: Session, cache: StaticCache, route_ids: list[str], now: datetime,
    quiet_minutes: float = 10.0, lookback_days: int = 3, limit: int = 500,
) -> dict:
    trips = session.execute(
        _FINISHED_TRIPS_SQL,
        {"since": now - timedelta(days=lookback_days), "cutoff": now - timedelta(minutes=quiet_minutes),
         "rids": route_ids, "limit": limit},
    ).all()
    stats = Counter()
    for trip_id, service_date, n in trips:
        plan = cache.get_trip(trip_id)
        rows = session.execute(_TRIP_POSITIONS_SQL, {"trip_id": trip_id, "service_date": service_date}).all()
        estimates: list[ArrivalEstimate] = []
        status = "no_schedule"
        if plan is not None:
            times = np.array([float(r.epoch_s) for r in rows])
            dists = np.array([np.nan if r.dist_along_m is None else r.dist_along_m for r in rows], dtype=float)
            estimates = infer_trip_arrivals(times, dists, plan)
            status = "ok" if estimates else "no_arrivals"
        vehicle = Counter(r.vehicle_id for r in rows).most_common(1)[0][0] if rows else None
        if estimates:
            values = []
            for e in estimates:
                actual = from_epoch(e.arrival_epoch)
                sched = service_time_to_utc(service_date, plan.arr_secs[e.stop_index])
                values.append(dict(
                    trip_id=trip_id, service_date=service_date, stop_sequence=int(plan.seqs[e.stop_index]),
                    stop_id=plan.stop_ids[e.stop_index], route_id=plan.route_id, direction_id=plan.direction_id,
                    vehicle_id=vehicle, actual_arrival=actual, scheduled_arrival=sched,
                    delay_seconds=(actual - sched).total_seconds(), method=METHOD,
                    confidence=e.confidence, bracket_gap_seconds=e.gap_s,
                ))
                stats[e.confidence] += 1
            session.execute(pg_insert(ActualArrival).values(values).on_conflict_do_nothing())
        session.execute(pg_insert(TripProcessing).values(
            trip_id=trip_id, service_date=service_date, n_positions=len(rows),
            n_arrivals=len(estimates), status=status,
        ).on_conflict_do_nothing())
        stats[f"trips_{status}"] += 1
    filled = session.execute(_FILL_SNAPSHOTS_SQL, {"since": now - timedelta(days=lookback_days + 1)}).rowcount
    stats["snapshots_filled"] = filled or 0
    if trips:
        log.info("Arrival inference: %s", dict(stats))
    return dict(stats)
