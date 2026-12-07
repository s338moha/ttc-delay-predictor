"""Historical aggregates (computed in SQL) and an in-memory lookup used as model features."""
from __future__ import annotations

import logging
import statistics
import time
from collections import defaultdict

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.db import db_local_tz
from app.ml.features import StatsSource
from app.models import StopHourStat

log = logging.getLogger(__name__)

_COMPUTE_SQL = text(
    """
    WITH a AS (
        SELECT aa.route_id, COALESCE(aa.direction_id, 0) AS direction_id, aa.stop_id, aa.trip_id,
               aa.service_date, aa.stop_sequence, aa.actual_arrival, aa.delay_seconds, st.dist_along_m,
               CASE EXTRACT(ISODOW FROM aa.actual_arrival AT TIME ZONE :tz)
                    WHEN 6 THEN 'saturday' WHEN 7 THEN 'sunday' ELSE 'weekday' END AS day_type,
               EXTRACT(HOUR FROM aa.actual_arrival AT TIME ZONE :tz)::int AS hour
        FROM actual_arrivals aa
        LEFT JOIN stop_times st ON st.trip_id = aa.trip_id AND st.stop_sequence = aa.stop_sequence
        WHERE aa.actual_arrival >= now() - make_interval(days => :days)
          AND aa.confidence IN ('high', 'medium')
          AND aa.route_id = ANY(:rids)
    ), s AS (
        SELECT *,
               (dist_along_m - LAG(dist_along_m) OVER w)
                 / NULLIF(EXTRACT(EPOCH FROM actual_arrival - LAG(actual_arrival) OVER w), 0) AS seg_speed
        FROM a
        WINDOW w AS (PARTITION BY trip_id, service_date ORDER BY stop_sequence)
    )
    INSERT INTO stop_hour_stats
        (route_id, direction_id, stop_id, day_type, hour, median_delay_s, median_speed_mps, n, computed_at)
    SELECT route_id, direction_id, stop_id, day_type, hour,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY delay_seconds),
           percentile_cont(0.5) WITHIN GROUP (ORDER BY seg_speed) FILTER (WHERE seg_speed BETWEEN 0.2 AND 25),
           count(*), now()
    FROM s
    GROUP BY route_id, direction_id, stop_id, day_type, hour
    """
)


def compute_stop_hour_stats(session: Session, route_ids: list[str], lookback_days: int) -> int:
    session.execute(delete(StopHourStat).where(StopHourStat.route_id.in_(route_ids)))
    res = session.execute(_COMPUTE_SQL, {"days": lookback_days, "rids": route_ids, "tz": db_local_tz(session)})
    log.info("Recomputed stop_hour_stats: %s rows", res.rowcount)
    return res.rowcount or 0


class StatsLookup(StatsSource):
    MIN_N = 3

    def __init__(self) -> None:
        self._delay: dict[tuple, float] = {}
        self._speed: dict[tuple, float] = {}
        self._loaded = 0.0

    def load(self, session: Session) -> None:
        delay, speeds = {}, defaultdict(list)
        for r in session.execute(select(StopHourStat)).scalars():
            if r.n < self.MIN_N:
                continue
            if r.median_delay_s is not None:
                delay[(r.route_id, r.direction_id, r.stop_id, r.day_type, r.hour)] = r.median_delay_s
            if r.median_speed_mps is not None:
                speeds[(r.route_id, r.direction_id, r.day_type, r.hour)].append(r.median_speed_mps)
        self._delay = delay
        self._speed = {k: statistics.median(v) for k, v in speeds.items() if v}
        self._loaded = time.monotonic()

    def maybe_reload(self, session: Session, every_s: float = 600) -> None:
        if time.monotonic() - self._loaded > every_s or not self._loaded:
            self.load(session)

    def delay(self, route_id, direction_id, stop_id, day_type, hour):
        return self._delay.get((route_id, direction_id, stop_id, day_type, hour))

    def speed(self, route_id, direction_id, day_type, hour):
        return self._speed.get((route_id, direction_id, day_type, hour))
