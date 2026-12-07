"""In-memory cache of the static schedule for tracked routes (a few MB for one route)."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.geo import ShapeGeometry
from app.models import GtfsFeed

log = logging.getLogger(__name__)


@dataclass
class TripPlan:
    trip_id: str
    route_id: str
    direction_id: int
    shape_id: str | None
    headsign: str | None
    seqs: np.ndarray
    stop_ids: list[str]
    arr_secs: np.ndarray
    dists: np.ndarray
    _idx: dict[int, int] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._idx = {int(s): i for i, s in enumerate(self.seqs)}

    def index_of(self, stop_sequence: int) -> int | None:
        return self._idx.get(int(stop_sequence))

    @property
    def first_secs(self) -> float:
        return float(self.arr_secs[0])

    @property
    def has_dists(self) -> bool:
        return bool(len(self.dists)) and not np.isnan(self.dists).any() and bool(np.all(np.diff(self.dists) >= 0))

    def scheduled_secs_at(self, dist_m: float | None, fallback_idx: int | None = None) -> float | None:
        """Scheduled time (service-day seconds) for the vehicle's current position on the route."""
        if dist_m is not None and self.has_dists:
            return float(np.interp(dist_m, self.dists, self.arr_secs))
        if fallback_idx is not None:
            return float(self.arr_secs[fallback_idx])
        return None


class StaticCache:
    def __init__(self, route_ids: list[str]):
        self.route_ids = route_ids
        self.trips: dict[str, TripPlan] = {}
        self.shapes: dict[str, ShapeGeometry] = {}
        self.feed_version: str | None = None

    def load(self, session: Session) -> None:
        params = {"rids": list(self.route_ids)}
        bind = session.connection()
        trips = pd.read_sql(
            text("SELECT trip_id, route_id, direction_id, shape_id, headsign FROM trips WHERE route_id = ANY(:rids)"),
            bind, params=params,
        )
        st = pd.read_sql(
            text(
                "SELECT st.trip_id, st.stop_sequence, st.stop_id, st.arrival_secs, st.dist_along_m "
                "FROM stop_times st JOIN trips t USING (trip_id) WHERE t.route_id = ANY(:rids) "
                "ORDER BY st.trip_id, st.stop_sequence"
            ),
            bind, params=params,
        )
        shp = pd.read_sql(
            text(
                "SELECT shape_id, lat, lon, dist_m FROM shape_points WHERE shape_id IN "
                "(SELECT DISTINCT shape_id FROM trips WHERE route_id = ANY(:rids)) ORDER BY shape_id, seq"
            ),
            bind, params=params,
        )
        meta = trips.set_index("trip_id")
        plans: dict[str, TripPlan] = {}
        for tid, g in st.groupby("trip_id", sort=False):
            if tid not in meta.index:
                continue
            m = meta.loc[tid]
            plans[tid] = TripPlan(
                trip_id=tid, route_id=m.route_id, direction_id=int(m.direction_id),
                shape_id=m.shape_id, headsign=m.headsign,
                seqs=g.stop_sequence.to_numpy(int), stop_ids=g.stop_id.tolist(),
                arr_secs=g.arrival_secs.to_numpy(float), dists=g.dist_along_m.to_numpy(float),
            )
        shapes = {}
        for sid, g in shp.groupby("shape_id", sort=False):
            if len(g) >= 2:
                shapes[sid] = ShapeGeometry(g.lat.to_numpy(), g.lon.to_numpy(), g.dist_m.to_numpy(float))
        self.trips, self.shapes = plans, shapes
        self.feed_version = session.scalar(select(GtfsFeed.feed_version).order_by(GtfsFeed.loaded_at.desc()).limit(1))
        log.info("Static cache: %d trips, %d shapes (feed %s)", len(plans), len(shapes), self.feed_version)

    def refresh_if_changed(self, session: Session) -> bool:
        latest = session.scalar(select(GtfsFeed.feed_version).order_by(GtfsFeed.loaded_at.desc()).limit(1))
        if latest != self.feed_version:
            self.load(session)
            return True
        return False

    def get_trip(self, trip_id: str | None) -> TripPlan | None:
        return self.trips.get(trip_id) if trip_id else None

    def get_shape(self, shape_id: str | None) -> ShapeGeometry | None:
        return self.shapes.get(shape_id) if shape_id else None

    def is_empty(self) -> bool:
        return not self.trips


def latest_feed_loaded_at(session: Session):
    return session.scalar(select(func.max(GtfsFeed.loaded_at)))
