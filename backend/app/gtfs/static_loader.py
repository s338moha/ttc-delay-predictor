"""Download and load the TTC static GTFS feed (City of Toronto Open Data) for the tracked routes.

Only rows for the configured routes are written, so the database stays small even though the full
feed's stop_times.txt has ~3.3M rows. stop_times is streamed in chunks so memory stays bounded.
"""
from __future__ import annotations

import hashlib
import io
import logging
import time
import zipfile
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests
from sqlalchemy import delete, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import GtfsFeed, Route, RouteStop, ShapePoint, Stop, StopTime, Trip

log = logging.getLogger(__name__)
BATCH = 5000


def resolve_static_url(settings: Settings) -> str:
    """Find the current zip URL via the CKAN API rather than hard-coding a resource link."""
    if settings.gtfs_static_url:
        return settings.gtfs_static_url
    resp = requests.get(
        f"{settings.ckan_base_url}/api/3/action/package_show",
        params={"id": settings.gtfs_ckan_package},
        timeout=settings.http_timeout_seconds,
    )
    resp.raise_for_status()
    resources = resp.json()["result"]["resources"]
    zips = [r for r in resources if r.get("url", "").lower().endswith(".zip") or r.get("format", "").upper() == "ZIP"]
    if not zips:
        raise RuntimeError(f"No zip resource in CKAN package {settings.gtfs_ckan_package}")
    zips.sort(key=lambda r: r.get("last_modified") or r.get("created") or "", reverse=True)
    return zips[0]["url"]


def download(url: str, cache_dir: str | Path, max_age_hours: float = 6.0) -> Path:
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / f"gtfs-{hashlib.sha1(url.encode()).hexdigest()[:12]}.zip"
    if target.exists() and (time.time() - target.stat().st_mtime) < max_age_hours * 3600:
        log.info("Using cached GTFS zip %s", target)
        return target
    log.info("Downloading static GTFS from %s", url)
    tmp = target.with_suffix(".part")
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                f.write(chunk)
    with zipfile.ZipFile(tmp) as zf:  # validate before replacing the cached copy
        if "trips.txt" not in zf.namelist():
            raise RuntimeError("Downloaded file is not a GTFS feed")
    tmp.replace(target)
    return target


def _read(zf: zipfile.ZipFile, name: str, **kw) -> pd.DataFrame:
    with zf.open(name) as raw:
        return pd.read_csv(
            io.TextIOWrapper(raw, encoding="utf-8-sig"), dtype=str, keep_default_na=False, **kw
        )


def _read_chunks(zf: zipfile.ZipFile, name: str, chunksize: int, **kw):
    with zf.open(name) as raw:
        yield from pd.read_csv(
            io.TextIOWrapper(raw, encoding="utf-8-sig"), dtype=str, keep_default_na=False, chunksize=chunksize, **kw
        )


def _secs(series: pd.Series) -> pd.Series:
    parts = series.str.strip().str.split(":", expand=True).astype(int)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def _num(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series.replace("", None), errors="coerce")


def _date(v: str | None):
    return datetime.strptime(v, "%Y%m%d").date() if v else None


def _bulk_insert(session: Session, model, rows: list[dict]) -> None:
    for i in range(0, len(rows), BATCH):
        session.execute(insert(model), rows[i : i + BATCH])


def _none_if_nan(v):
    return None if pd.isna(v) else v


def build_route_stops(trips: pd.DataFrame, st: pd.DataFrame, stops: pd.DataFrame, shapes: pd.DataFrame) -> list[dict]:
    """Ordered stop list per (route, direction) covering EVERY stop served in that direction.

    Routes have branches, short turns and replacement-bus patterns (504 currently runs a 504C
    replacement bus more often than the full streetcar pattern), so no single trip lists every stop.
    We pick the "main" shape — the longest shape carrying >=5% of the direction's trips — and order
    all of the direction's stops by their projection onto it.
    """
    from app.geo import ShapeGeometry

    loc = stops.set_index("stop_id")[["stop_lat", "stop_lon"]].astype(float)
    shape_len = shapes.groupby("shape_id").dist_m.max()
    rows: list[dict] = []
    for (rid, did), grp in trips.groupby(["route_id", "direction_id"]):
        counts = grp.shape_id.value_counts()
        frequent = counts[counts >= max(1, 0.05 * len(grp))].index
        lengths = shape_len.reindex(frequent).fillna(0)
        main = lengths.idxmax() if len(lengths) else counts.idxmax()
        pts = shapes[shapes.shape_id == main]
        geom = ShapeGeometry(pts.shape_pt_lat.astype(float).to_numpy(), pts.shape_pt_lon.astype(float).to_numpy(),
                             pts.dist_m.to_numpy(float))
        headsign = grp[grp.shape_id == main].trip_headsign.mode().iloc[0] or None
        stop_ids = [s for s in st[st.trip_id.isin(grp.trip_id)].stop_id.unique() if s in loc.index]
        proj = sorted(((geom.project(*loc.loc[s])[0], s) for s in stop_ids), key=lambda x: x[0])
        for order, (dist, sid) in enumerate(proj):
            rows.append(dict(route_id=rid, direction_id=int(did or 0), stop_id=sid, stop_order=order,
                             dist_along_m=float(dist), shape_id=main, headsign=headsign))
    return rows


def load_static_gtfs(
    session: Session, zip_path: str | Path, route_ids: list[str], source_url: str = "", force: bool = False
) -> dict:
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        version, start, end = None, None, None
        if "feed_info.txt" in names:
            fi = _read(zf, "feed_info.txt")
            if len(fi):
                version = fi.iloc[0].get("feed_version") or None
                start, end = _date(fi.iloc[0].get("feed_start_date")), _date(fi.iloc[0].get("feed_end_date"))
        if not version:
            version = "sha-" + hashlib.sha1(Path(zip_path).read_bytes()).hexdigest()[:12]
        if not force and session.get(GtfsFeed, version) is not None:
            log.info("GTFS feed %s already loaded; skipping", version)
            return {"status": "unchanged", "feed_version": version}

        routes = _read(zf, "routes.txt")
        sel = routes[routes.route_id.isin(route_ids) | routes.route_short_name.isin(route_ids)]
        if sel.empty:
            raise RuntimeError(f"None of routes {route_ids} found in feed {version}")
        rids = list(sel.route_id)

        trips = _read(zf, "trips.txt")
        trips = trips[trips.route_id.isin(rids)].copy()
        trip_ids = set(trips.trip_id)

        st_parts = []
        for chunk in _read_chunks(
            zf,
            "stop_times.txt",
            500_000,
            usecols=["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence", "shape_dist_traveled"],
        ):
            st_parts.append(chunk[chunk.trip_id.isin(trip_ids)])
        st = pd.concat(st_parts, ignore_index=True)
        st = st[st.arrival_time != ""].copy()
        st["arrival_secs"] = _secs(st.arrival_time)
        dep = st.departure_time.where(st.departure_time != "", st.arrival_time)
        st["departure_secs"] = _secs(dep)
        st["stop_sequence"] = st.stop_sequence.astype(int)
        st["dist_along_m"] = _num(st.shape_dist_traveled)
        st = st.drop_duplicates(["trip_id", "stop_sequence"])

        stops = _read(zf, "stops.txt")
        stops = stops[stops.stop_id.isin(set(st.stop_id))].copy()

        shape_ids = set(trips.shape_id) - {""}
        shapes = _read(zf, "shapes.txt")
        shapes = shapes[shapes.shape_id.isin(shape_ids)].copy()
        shapes["seq"] = shapes.shape_pt_sequence.astype(int)
        shapes["dist_m"] = _num(shapes.get("shape_dist_traveled", pd.Series("", index=shapes.index)))
        shapes = shapes.sort_values(["shape_id", "seq"])

    route_stop_rows = build_route_stops(trips, st, stops, shapes)

    # ------------------------------------------------------------------ write (single transaction)
    old_shapes = set(session.scalars(select(Trip.shape_id).where(Trip.route_id.in_(rids)).distinct()))
    old_trips = select(Trip.trip_id).where(Trip.route_id.in_(rids))
    session.execute(delete(StopTime).where(StopTime.trip_id.in_(old_trips)))
    session.execute(delete(Trip).where(Trip.route_id.in_(rids)))
    session.execute(delete(RouteStop).where(RouteStop.route_id.in_(rids)))
    session.execute(delete(ShapePoint).where(ShapePoint.shape_id.in_((old_shapes | shape_ids) - {None})))

    route_rows = [
        dict(route_id=r.route_id, short_name=r.route_short_name, long_name=r.route_long_name,
             description=r.route_desc or None, route_type=int(r.route_type or 3),
             color=r.route_color or None, text_color=r.route_text_color or None)
        for r in sel.itertuples()
    ]
    stmt = pg_insert(Route).values(route_rows)
    session.execute(stmt.on_conflict_do_update(
        index_elements=[Route.route_id],
        set_={c: stmt.excluded[c] for c in ("short_name", "long_name", "description", "route_type", "color", "text_color")},
    ))

    stop_rows = [
        dict(stop_id=s.stop_id, stop_code=s.stop_code or None, name=s.stop_name, lat=float(s.stop_lat), lon=float(s.stop_lon))
        for s in stops.itertuples() if s.stop_lat and s.stop_lon
    ]
    for i in range(0, len(stop_rows), BATCH):
        stmt = pg_insert(Stop).values(stop_rows[i : i + BATCH])
        session.execute(stmt.on_conflict_do_update(
            index_elements=[Stop.stop_id], set_={c: stmt.excluded[c] for c in ("stop_code", "name", "lat", "lon")}
        ))

    _bulk_insert(session, Trip, [
        dict(trip_id=t.trip_id, route_id=t.route_id, service_id=t.service_id, direction_id=int(t.direction_id or 0),
             headsign=t.trip_headsign or None, shape_id=t.shape_id or None, block_id=t.block_id or None,
             feed_version=version)
        for t in trips.itertuples()
    ])
    _bulk_insert(session, StopTime, [
        dict(trip_id=r.trip_id, stop_sequence=int(r.stop_sequence), stop_id=r.stop_id, arrival_secs=int(r.arrival_secs),
             departure_secs=int(r.departure_secs), dist_along_m=_none_if_nan(r.dist_along_m))
        for r in st.itertuples()
    ])
    _bulk_insert(session, ShapePoint, [
        dict(shape_id=r.shape_id, seq=int(r.seq), lat=float(r.shape_pt_lat), lon=float(r.shape_pt_lon),
             dist_m=_none_if_nan(r.dist_m))
        for r in shapes.itertuples()
    ])
    _bulk_insert(session, RouteStop, route_stop_rows)
    session.merge(GtfsFeed(feed_version=version, source_url=source_url, start_date=start, end_date=end))

    summary = dict(status="loaded", feed_version=version, routes=rids, trips=len(trips), stop_times=len(st),
                   stops=len(stop_rows), shape_points=len(shapes), route_stops=len(route_stop_rows))
    log.info("Loaded static GTFS: %s", summary)
    return summary
