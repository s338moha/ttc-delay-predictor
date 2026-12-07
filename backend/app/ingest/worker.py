"""The always-on ingestion worker.

Every `poll_interval_seconds` it:
  1. fetches VehiclePositions + TripUpdates (with retry/backoff),
  2. validates and de-duplicates observations,
  3. projects each GPS fix onto the route shape (distance along route) and tracks recent speed,
  4. appends new positions (ON CONFLICT DO NOTHING on (vehicle_id, observed_at) -> idempotent),
  5. upserts current vehicle state and the latest official ETAs,
  6. freezes prediction snapshots (official, scheduled, baseline, ML) when an ETA crosses a horizon.
Periodically it also infers actual arrivals, recomputes historical stats, and refreshes static GTFS.

All state needed after a restart lives in PostgreSQL; in-memory state (speed history, captured
snapshot keys) is either rebuilt from the DB on startup or is short-lived by design.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.arrivals import process_finished_trips
from app.config import Settings
from app.gtfs.cache import StaticCache
from app.ingest.fetch import FeedError, FeedFetcher
from app.ingest.realtime import StopEta, VehicleObs, parse_trip_updates, parse_vehicle_positions
from app.ml.features import VehicleState, compute_features
from app.ml.registry import ModelRegistry
from app.ml.stats import StatsLookup, compute_stop_hour_stats
from app.models import IngestionRun, OfficialEtaLatest, PredictionSnapshot, Vehicle, VehiclePosition
from app.timeutil import infer_service_date, to_local, utcnow

log = logging.getLogger(__name__)

MAX_OFF_ROUTE_M = 150.0   # fixes farther than this from the shape are kept but not given a route distance
SPEED_WINDOW_S = 300.0
MIN_SPEED_SPAN_S = 60.0
ETA_STALE_S = 180.0


@dataclass
class _Hist:
    trip_id: str | None
    points: deque  # (epoch, dist)


class IngestWorker:
    def __init__(
        self,
        settings: Settings,
        Session: sessionmaker[Session],
        fetcher: FeedFetcher | None = None,
        registry: ModelRegistry | None = None,
        clock=utcnow,
    ):
        self.s = settings
        self.Session = Session
        self.fetcher = fetcher or FeedFetcher(settings.http_timeout_seconds, settings.http_max_retries)
        self.registry = registry or ModelRegistry(settings.model_dir)
        self.clock = clock
        self.cache = StaticCache(settings.route_ids)
        self.stats = StatsLookup()
        self.history: dict[str, _Hist] = {}
        self.captured: set[tuple] = set()

    # ------------------------------------------------------------------ lifecycle
    def startup(self) -> None:
        with self.Session() as session:
            self.cache.load(session)
            self.stats.load(session)
            since = to_local(self.clock()).date() - timedelta(days=1)
            rows = session.execute(
                select(PredictionSnapshot.trip_id, PredictionSnapshot.service_date,
                       PredictionSnapshot.stop_sequence, PredictionSnapshot.horizon_min)
                .where(PredictionSnapshot.service_date >= since)
            ).all()
            self.captured = {tuple(r) for r in rows}
        self.registry.maybe_reload()
        if self.cache.is_empty():
            log.warning("Static GTFS cache is empty - run `python -m app.cli load-gtfs` first")

    # ------------------------------------------------------------------ one poll
    def poll_once(self) -> dict:
        started = self.clock()
        errors: list[str] = []
        feeds = {}
        for name, url in (("vehicles", self.s.vehicles_feed_url), ("trips", self.s.trip_updates_feed_url)):
            try:
                feeds[name] = self.fetcher.fetch(url)
            except FeedError as e:
                errors.append(f"{name}: {e}")
                log.error("Feed fetch failed: %s", e)
        now = self.clock()
        obs, rej = (parse_vehicle_positions(feeds["vehicles"], self.s.route_ids, now)
                    if "vehicles" in feeds else ([], Counter()))
        etas, rej2 = (parse_trip_updates(feeds["trips"], self.s.route_ids, now)
                      if "trips" in feeds else ([], Counter()))
        rej.update(rej2)
        self.registry.maybe_reload()

        summary = dict(vehicles=len(obs), etas=len(etas), new_positions=0, snapshots=0, rejected=dict(rej))
        with self.Session() as session, session.begin():
            states, rows = self._process_positions(obs)
            if rows:
                res = session.execute(
                    pg_insert(VehiclePosition).values(rows)
                    .on_conflict_do_nothing(constraint="uq_vehicle_positions_vehicle_observed")
                    .returning(VehiclePosition.id)
                )
                summary["new_positions"] = len(res.all())
            self._upsert_vehicles(session, states, now)
            self._upsert_etas(session, etas, now)
            summary["snapshots"] = self._write_snapshots(session, etas, states, now)
            status = "ok" if not errors else ("partial" if feeds else "error")
            session.add(IngestionRun(
                job="poll", started_at=started, finished_at=self.clock(), status=status,
                n_vehicles=len(obs), n_new_positions=summary["new_positions"], n_etas=len(etas),
                n_snapshots=summary["snapshots"], n_rejected=sum(rej.values()),
                detail="; ".join(errors) or (str(dict(rej)) if rej else None),
            ))
        summary["status"] = status
        log.info("poll %s: %d vehicles, %d new positions, %d etas, %d snapshots",
                 status, len(obs), summary["new_positions"], len(etas), summary["snapshots"])
        return summary

    # ------------------------------------------------------------------ helpers
    def _process_positions(self, obs: list[VehicleObs]) -> tuple[list[VehicleState], list[dict]]:
        states, rows = [], []
        for o in obs:
            plan = self.cache.get_trip(o.trip_id)
            shape = self.cache.get_shape(plan.shape_id) if plan else None
            service_date = infer_service_date(plan.first_secs, o.observed_at) if plan else None
            hist = self.history.get(o.vehicle_id)
            if hist is None or hist.trip_id != o.trip_id:
                hist = self.history[o.vehicle_id] = _Hist(o.trip_id, deque(maxlen=64))
            dist = None
            if shape is not None:
                hint = hist.points[-1][1] if hist.points else None
                dist, offset = shape.project(o.lat, o.lon, hint_m=hint)
                if offset > MAX_OFF_ROUTE_M:
                    dist = None
            t = o.observed_at.timestamp()
            if dist is not None and (not hist.points or hist.points[-1][0] < t):
                hist.points.append((t, dist))
            recent = None
            pts = [p for p in hist.points if t - p[0] <= SPEED_WINDOW_S]
            if len(pts) >= 2 and pts[-1][0] - pts[0][0] >= MIN_SPEED_SPAN_S:
                recent = max(0.0, (pts[-1][1] - pts[0][1]) / (pts[-1][0] - pts[0][0]))
            st = VehicleState(
                vehicle_id=o.vehicle_id, trip_id=o.trip_id, service_date=service_date, lat=o.lat, lon=o.lon,
                dist_along_m=dist, speed_mps=o.speed_mps, recent_speed_mps=recent,
                current_stop_sequence=o.current_stop_sequence, current_status=o.current_status,
                observed_at=o.observed_at, bearing=o.bearing,
            )
            states.append(st)
            rows.append(dict(
                vehicle_id=o.vehicle_id, route_id=o.route_id, trip_id=o.trip_id, service_date=service_date,
                lat=o.lat, lon=o.lon, bearing=o.bearing, speed_mps=o.speed_mps, dist_along_m=dist,
                current_stop_sequence=o.current_stop_sequence, current_status=o.current_status,
                observed_at=o.observed_at,
            ))
        return states, rows

    def _upsert_vehicles(self, session: Session, states: list[VehicleState], now: datetime) -> None:
        if not states:
            return
        route_by_trip = {}
        for st in states:
            plan = self.cache.get_trip(st.trip_id)
            route_by_trip[st.vehicle_id] = plan.route_id if plan else None
        values = [dict(
            vehicle_id=st.vehicle_id, route_id=route_by_trip[st.vehicle_id] or self.s.route_ids[0],
            trip_id=st.trip_id, service_date=st.service_date, lat=st.lat, lon=st.lon, bearing=st.bearing,
            speed_mps=st.speed_mps, recent_speed_mps=st.recent_speed_mps, dist_along_m=st.dist_along_m,
            current_stop_sequence=st.current_stop_sequence, current_status=st.current_status,
            observed_at=st.observed_at, updated_at=now,
        ) for st in states]
        stmt = pg_insert(Vehicle).values(values)
        cols = [c for c in values[0] if c != "vehicle_id"]
        session.execute(stmt.on_conflict_do_update(
            index_elements=[Vehicle.vehicle_id],
            set_={c: stmt.excluded[c] for c in cols},
            where=Vehicle.observed_at <= stmt.excluded.observed_at,
        ))

    def _upsert_etas(self, session: Session, etas: list[StopEta], now: datetime) -> None:
        if etas:
            values = []
            for e in etas:
                plan = self.cache.get_trip(e.trip_id)
                idx = plan.index_of(e.stop_sequence) if plan else None
                values.append(dict(
                    trip_id=e.trip_id, stop_sequence=e.stop_sequence,
                    stop_id=plan.stop_ids[idx] if idx is not None else None,
                    route_id=e.route_id, vehicle_id=e.vehicle_id, predicted_arrival=e.predicted_arrival,
                    feed_timestamp=e.feed_timestamp, updated_at=now,
                ))
            for i in range(0, len(values), 2000):
                stmt = pg_insert(OfficialEtaLatest).values(values[i : i + 2000])
                session.execute(stmt.on_conflict_do_update(
                    index_elements=[OfficialEtaLatest.trip_id, OfficialEtaLatest.stop_sequence],
                    set_={c: stmt.excluded[c] for c in ("stop_id", "route_id", "vehicle_id", "predicted_arrival",
                                                         "feed_timestamp", "updated_at")},
                ))
        session.execute(delete(OfficialEtaLatest).where(OfficialEtaLatest.updated_at < now - timedelta(seconds=ETA_STALE_S)))

    def _write_snapshots(self, session: Session, etas: list[StopEta], states: list[VehicleState], now: datetime) -> int:
        by_trip = {st.trip_id: st for st in states if st.trip_id}
        horizons = self.s.snapshot_horizons
        pending = []
        for e in etas:
            st = by_trip.get(e.trip_id)
            if st is None or st.dist_along_m is None or st.service_date is None:
                continue
            if (now - st.observed_at).total_seconds() > self.s.max_vehicle_obs_age_seconds:
                continue
            plan = self.cache.get_trip(e.trip_id)
            idx = plan.index_of(e.stop_sequence) if plan else None
            if idx is None:
                continue
            if plan.has_dists and plan.dists[idx] - st.dist_along_m < -30:
                continue  # vehicle is already past this stop
            mins = (e.predicted_arrival - now).total_seconds() / 60.0
            for h in horizons:
                if not (h - 1.0 < mins <= h):
                    continue
                key = (e.trip_id, st.service_date, e.stop_sequence, h)
                if key in self.captured:
                    continue
                feats, extra = compute_features(
                    at=now, vehicle=st, plan=plan, target_idx=idx, service_date=st.service_date,
                    official_arrival=e.predicted_arrival, stats=self.stats,
                )
                pending.append((key, feats, extra, e, st, plan, idx))
        if not pending:
            return 0
        preds = self.registry.predict([p[1] for p in pending])
        version = self.registry.version
        rows = []
        for i, (key, feats, extra, e, st, plan, idx) in enumerate(pending):
            ml = lo = hi = None
            if preds is not None:
                p, l, u = preds[i]
                ml = now + timedelta(seconds=p)
                lo = now + timedelta(seconds=l) if l is not None else None
                hi = now + timedelta(seconds=u) if u is not None else None
            rows.append(dict(
                route_id=plan.route_id, direction_id=plan.direction_id, trip_id=e.trip_id,
                service_date=st.service_date, stop_sequence=e.stop_sequence, stop_id=plan.stop_ids[idx],
                vehicle_id=st.vehicle_id, horizon_min=key[3], snapshot_at=now,
                official_predicted_arrival=e.predicted_arrival, scheduled_arrival=extra["scheduled_arrival"],
                baseline_predicted_arrival=extra["baseline_arrival"], ml_predicted_arrival=ml,
                ml_lower=lo, ml_upper=hi, model_version=version if ml else None, features=feats,
            ))
        res = session.execute(
            pg_insert(PredictionSnapshot).values(rows)
            .on_conflict_do_nothing(constraint="uq_prediction_snapshot_key")
            .returning(PredictionSnapshot.id)
        )
        n = len(res.all())
        self.captured.update(p[0] for p in pending)
        return n

    # ------------------------------------------------------------------ periodic jobs
    def run_arrival_inference(self) -> dict:
        with self.Session() as session, session.begin():
            return process_finished_trips(
                session, self.cache, self.s.route_ids, self.clock(), quiet_minutes=self.s.trip_quiet_minutes
            )

    def run_stats(self) -> None:
        with self.Session() as session, session.begin():
            compute_stop_hour_stats(session, self.s.route_ids, self.s.stats_lookback_days)
            cutoff = self.clock() - timedelta(days=self.s.ingestion_log_retention_days)
            session.execute(delete(IngestionRun).where(IngestionRun.started_at < cutoff))
        with self.Session() as session:
            self.stats.load(session)
        # forget stale in-memory state
        today = to_local(self.clock()).date()
        self.captured = {k for k in self.captured if (today - k[1]).days <= 1}
        cutoff_t = time.time() - 3600
        self.history = {v: h for v, h in self.history.items() if h.points and h.points[-1][0] > cutoff_t}

    def refresh_static(self) -> None:
        from app.gtfs.static_loader import download, load_static_gtfs, resolve_static_url

        url = resolve_static_url(self.s)
        path = download(url, self.s.gtfs_cache_dir, max_age_hours=self.s.gtfs_refresh_hours)
        with self.Session() as session, session.begin():
            load_static_gtfs(session, path, self.s.route_ids, source_url=url)
        with self.Session() as session:
            self.cache.refresh_if_changed(session)

    def run_forever(self, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        self.startup()
        jobs = [
            ("arrival inference", self.s.arrival_inference_interval_seconds, self.run_arrival_inference),
            ("stats", self.s.stats_interval_seconds, self.run_stats),
            ("static GTFS refresh", self.s.gtfs_refresh_hours * 3600, self.refresh_static),
        ]
        next_run = {name: time.monotonic() + 30 for name, _, _ in jobs}
        log.info("Worker started: routes=%s interval=%ss", self.s.route_ids, self.s.poll_interval_seconds)
        while not stop.is_set():
            t0 = time.monotonic()
            try:
                self.poll_once()
            except Exception:
                log.exception("Poll failed; will retry next interval")
            for name, every, fn in jobs:
                if time.monotonic() >= next_run[name]:
                    try:
                        fn()
                    except Exception:
                        log.exception("Job %s failed", name)
                    next_run[name] = time.monotonic() + every
            stop.wait(max(0.0, self.s.poll_interval_seconds - (time.monotonic() - t0)))
        log.info("Worker stopped")
