"""Query logic behind the API endpoints (kept out of the route handlers for testability)."""
from __future__ import annotations

import time
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import db_local_tz
from app.gtfs.cache import StaticCache
from app.ml.features import VehicleState, compute_features
from app.ml.registry import ModelRegistry
from app.ml.stats import StatsLookup
from app.timeutil import infer_service_date, service_time_to_utc, utcnow


class AppState:
    """Process-wide caches for the API (static schedule, stats, model)."""

    def __init__(self, route_ids: list[str], model_dir: str):
        self.cache = StaticCache(route_ids)
        self.stats = StatsLookup()
        self.registry = ModelRegistry(model_dir)
        self._checked = 0.0

    def refresh(self, session: Session, every_s: float = 300) -> None:
        if self.cache.is_empty() or time.monotonic() - self._checked > every_s:
            if self.cache.is_empty():
                self.cache.load(session)
            else:
                self.cache.refresh_if_changed(session)
            self.stats.load(session)
            self._checked = time.monotonic()
        self.registry.maybe_reload()


# ----------------------------------------------------------------------------- live arrivals

_LIVE_SQL = text(
    """
    SELECT e.trip_id, e.stop_sequence, e.predicted_arrival, COALESCE(v.vehicle_id, e.vehicle_id) AS vehicle_id,
           v.lat, v.lon, v.bearing, v.dist_along_m, v.speed_mps, v.recent_speed_mps, v.current_stop_sequence,
           v.current_status, v.observed_at, v.service_date
    FROM official_eta_latest e
    LEFT JOIN LATERAL (
        SELECT * FROM vehicles v WHERE v.trip_id = e.trip_id AND v.observed_at > :fresh
        ORDER BY v.observed_at DESC LIMIT 1
    ) v ON TRUE
    WHERE e.stop_id = :stop_id AND e.predicted_arrival > :not_before
      AND (CAST(:route_id AS text) IS NULL OR e.route_id = :route_id)
    ORDER BY e.predicted_arrival
    LIMIT :limit
    """
)


def _eta(at: datetime | None, now: datetime, lower=None, upper=None) -> dict | None:
    if at is None:
        return None
    return {"arrival": at, "minutes": round((at - now).total_seconds() / 60, 2), "lower": lower, "upper": upper}


def live_arrivals(session: Session, st: AppState, stop_id: str, route_id: str | None, limit: int = 6) -> dict:
    now = utcnow()
    rows = session.execute(_LIVE_SQL, {
        "stop_id": stop_id, "route_id": route_id, "fresh": now - timedelta(minutes=10),
        "not_before": now - timedelta(minutes=1), "limit": limit,
    }).all()
    items, feats_batch = [], []
    for r in rows:
        plan = st.cache.get_trip(r.trip_id)
        idx = plan.index_of(r.stop_sequence) if plan else None
        item = {
            "trip_id": r.trip_id, "vehicle_id": r.vehicle_id,
            "headsign": plan.headsign if plan else None, "direction_id": plan.direction_id if plan else None,
            "official": _eta(r.predicted_arrival, now), "scheduled": None, "baseline": None, "ml": None,
            "dist_remaining_m": None, "stops_away": None,
            "vehicle_age_s": (now - r.observed_at).total_seconds() if r.observed_at else None,
        }
        if plan is not None and idx is not None:
            sdate = r.service_date or infer_service_date(plan.first_secs, now)
            item["scheduled"] = _eta(service_time_to_utc(sdate, plan.arr_secs[idx]), now)
            if r.observed_at is not None and r.dist_along_m is not None:
                vs = VehicleState(
                    vehicle_id=r.vehicle_id, trip_id=r.trip_id, service_date=sdate, lat=r.lat, lon=r.lon,
                    dist_along_m=r.dist_along_m, speed_mps=r.speed_mps, recent_speed_mps=r.recent_speed_mps,
                    current_stop_sequence=r.current_stop_sequence, current_status=r.current_status,
                    observed_at=r.observed_at, bearing=r.bearing,
                )
                feats, extra = compute_features(at=now, vehicle=vs, plan=plan, target_idx=idx, service_date=sdate,
                                                official_arrival=r.predicted_arrival, stats=st.stats)
                item["baseline"] = _eta(extra["baseline_arrival"], now)
                item["dist_remaining_m"] = feats["dist_remaining_m"]
                item["stops_away"] = int(feats["stops_remaining"]) if feats["stops_remaining"] is not None else None
                feats_batch.append((len(items), feats))
        items.append(item)
    preds = st.registry.predict([f for _, f in feats_batch]) if feats_batch else None
    if preds:
        for (i, _), (p, lo, hi) in zip(feats_batch, preds):
            items[i]["ml"] = _eta(
                now + timedelta(seconds=p), now,
                now + timedelta(seconds=lo) if lo is not None else None,
                now + timedelta(seconds=hi) if hi is not None else None,
            )
    return {"generated_at": now, "model_version": st.registry.version, "arrivals": items}


# ----------------------------------------------------------------------------- evaluation

_METHOD_COLS = {
    "official_ttc": "official_predicted_arrival",
    "scheduled": "scheduled_arrival",
    "historical_speed_eta": "baseline_predicted_arrival",
    "ml": "ml_predicted_arrival",
}


def _method_sql(col: str, alias: str) -> str:
    e = f"EXTRACT(EPOCH FROM ({col} - actual_arrival))"
    return (
        f"count({col}) AS {alias}_n, avg(abs({e})) AS {alias}_mae, sqrt(avg(power({e}, 2))) AS {alias}_rmse, "
        f"avg({e}) AS {alias}_bias, avg(CASE WHEN abs({e}) <= 60 THEN 100.0 ELSE 0 END) "
        f"FILTER (WHERE {col} IS NOT NULL) AS {alias}_w60"
    )


def _eval_rows(session: Session, route_id: str, days: int, require_ml: bool, group: str) -> list[dict]:
    selects = ", ".join(_method_sql(c, a) for a, c in _METHOD_COLS.items())
    where = "route_id = :route_id AND actual_arrival IS NOT NULL AND actual_confidence IN ('high','medium') " \
            "AND snapshot_at >= :since"
    if require_ml:
        where += " AND ml_predicted_arrival IS NOT NULL"
    sql = text(f"SELECT {group} AS g, count(*) AS n, {selects} FROM prediction_snapshots WHERE {where} "
               f"GROUP BY g ORDER BY g")
    params = {"route_id": route_id, "since": utcnow() - timedelta(days=days), "tz": db_local_tz(session)}
    rows = session.execute(sql, params).mappings().all()
    out = []
    for r in rows:
        methods = {}
        for a in _METHOD_COLS:
            if r[f"{a}_n"]:
                methods[a] = {"n": r[f"{a}_n"], "mae_s": _fl(r[f"{a}_mae"]), "rmse_s": _fl(r[f"{a}_rmse"]),
                              "bias_s": _fl(r[f"{a}_bias"]), "within_60s_pct": _fl(r[f"{a}_w60"])}
        out.append({"g": int(r["g"]), "n": r["n"], "methods": methods})
    return out


def _fl(v):
    return None if v is None else round(float(v), 2)


def evaluation(session: Session, route_id: str, days: int, horizons: list[int]) -> dict:
    hz = lambda rows: [{"horizon_min": r["g"], "n": r["n"], "methods": r["methods"]}  # noqa: E731
                       for r in rows if r["g"] in horizons]
    n = session.execute(
        text("SELECT count(*) FROM prediction_snapshots WHERE route_id=:r AND actual_arrival IS NOT NULL "
             "AND actual_confidence IN ('high','medium') AND snapshot_at >= :since"),
        {"r": route_id, "since": utcnow() - timedelta(days=days)},
    ).scalar_one()
    versions = session.execute(
        text("SELECT DISTINCT model_version FROM prediction_snapshots WHERE route_id=:r AND model_version IS NOT NULL"),
        {"r": route_id},
    ).scalars().all()
    by_hour = _eval_rows(session, route_id, days, False,
                         "EXTRACT(HOUR FROM snapshot_at AT TIME ZONE :tz)::int")
    return {
        "route_id": route_id, "days": days, "n_labelled": n, "model_versions": sorted(versions),
        "all_methods": hz(_eval_rows(session, route_id, days, False, "horizon_min")),
        "with_ml": hz(_eval_rows(session, route_id, days, True, "horizon_min")),
        "by_hour": [{"hour": r["g"], "n": r["n"], "methods": r["methods"]} for r in by_hour],
    }


# ----------------------------------------------------------------------------- collection stats


def collection_stats(session: Session) -> dict:
    now = utcnow()
    q = lambda sql, **p: session.execute(text(sql), p)  # noqa: E731
    est = q("SELECT GREATEST(reltuples, 0)::bigint FROM pg_class WHERE relname = 'vehicle_positions'").scalar()
    exact_small = q("SELECT count(*) FROM (SELECT 1 FROM vehicle_positions LIMIT 1000000) s").scalar()
    first_last = q("SELECT min(observed_at), max(observed_at) FROM vehicle_positions").one()
    hourly = q(
        "SELECT date_trunc('hour', observed_at) AS h, count(*) AS n FROM vehicle_positions "
        "WHERE observed_at > :since GROUP BY h ORDER BY h", since=now - timedelta(hours=48)
    ).all()
    runs = q(
        "SELECT started_at, status, n_vehicles, n_new_positions, n_etas, n_snapshots, n_rejected, detail "
        "FROM ingestion_runs ORDER BY started_at DESC LIMIT 15"
    ).mappings().all()
    errors_24h = q("SELECT count(*) FROM ingestion_runs WHERE status <> 'ok' AND started_at > :s",
                   s=now - timedelta(hours=24)).scalar()
    polls_24h = q("SELECT count(*) FROM ingestion_runs WHERE started_at > :s", s=now - timedelta(hours=24)).scalar()
    return {
        "positions_total": int(exact_small if exact_small < 1_000_000 else est),
        "positions_24h": int(q("SELECT count(*) FROM vehicle_positions WHERE observed_at > :s",
                               s=now - timedelta(hours=24)).scalar()),
        "first_observation": first_last[0], "last_observation": first_last[1],
        "snapshots_total": int(q("SELECT count(*) FROM prediction_snapshots").scalar()),
        "snapshots_labelled": int(q("SELECT count(*) FROM prediction_snapshots WHERE actual_arrival IS NOT NULL").scalar()),
        "actual_arrivals": int(q("SELECT count(*) FROM actual_arrivals").scalar()),
        "actual_arrivals_by_confidence": dict(q("SELECT confidence, count(*) FROM actual_arrivals GROUP BY 1").all()),
        "trips_processed": int(q("SELECT count(*) FROM trip_processing").scalar()),
        "polls_24h": int(polls_24h), "poll_errors_24h": int(errors_24h),
        "hourly_positions": [{"hour": h, "count": n} for h, n in hourly],
        "recent_runs": [dict(r) for r in runs],
    }
