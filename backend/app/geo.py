"""Geometry: projecting GPS points onto a route shape to get distance-along-route (meters)."""
from __future__ import annotations

import math

import numpy as np

EARTH_RADIUS_M = 6_371_000.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


class ShapeGeometry:
    """A polyline in a local equirectangular projection (accurate to <0.1% at city scale).

    Distances along the shape use the GTFS `shape_dist_traveled` values when provided so they are on
    the same scale as `stop_times.shape_dist_traveled` (TTC publishes both in meters).
    """

    def __init__(self, lats: np.ndarray, lons: np.ndarray, dists: np.ndarray | None = None):
        lats = np.asarray(lats, dtype=float)
        lons = np.asarray(lons, dtype=float)
        if len(lats) < 2:
            raise ValueError("shape needs at least 2 points")
        self.lat0 = float(lats.mean())
        self.lon0 = float(lons.mean())
        self._kx = math.cos(math.radians(self.lat0)) * math.pi * EARTH_RADIUS_M / 180
        self._ky = math.pi * EARTH_RADIUS_M / 180
        self.xy = np.column_stack(((lons - self.lon0) * self._kx, (lats - self.lat0) * self._ky))
        seg = np.diff(self.xy, axis=0)
        self._seg = seg
        self._seg_len2 = np.maximum((seg**2).sum(axis=1), 1e-9)
        if dists is not None and not np.isnan(np.asarray(dists, dtype=float)).any():
            self.cum = np.asarray(dists, dtype=float)
        else:
            self.cum = np.concatenate(([0.0], np.cumsum(np.sqrt((seg**2).sum(axis=1)))))
        self.length = float(self.cum[-1])

    def to_xy(self, lat: float, lon: float) -> np.ndarray:
        return np.array(((lon - self.lon0) * self._kx, (lat - self.lat0) * self._ky))

    def project(
        self, lat: float, lon: float, hint_m: float | None = None, back_m: float = 300.0, ahead_m: float = 3000.0
    ) -> tuple[float, float]:
        """Return (distance_along_m, perpendicular_offset_m).

        `hint_m` (the vehicle's previous position along the shape) restricts the match to a window,
        which prevents snapping to the wrong leg where a route doubles back on itself.
        """
        p = self.to_xy(lat, lon)
        a = self.xy[:-1]
        t = np.clip(((p - a) * self._seg).sum(axis=1) / self._seg_len2, 0.0, 1.0)
        proj = a + self._seg * t[:, None]
        d2 = ((proj - p) ** 2).sum(axis=1)
        along = self.cum[:-1] + t * (self.cum[1:] - self.cum[:-1])
        if hint_m is not None:
            outside = (along < hint_m - back_m) | (along > hint_m + ahead_m)
            if not outside.all():
                d2 = np.where(outside, np.inf, d2)
        i = int(np.argmin(d2))
        return float(along[i]), float(math.sqrt(d2[i]))
