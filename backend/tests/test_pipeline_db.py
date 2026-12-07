"""End-to-end pipeline against a real PostgreSQL: static load -> polls -> arrivals -> snapshots -> API."""
from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.config import Settings
from app.gtfs.static_loader import load_static_gtfs
from app.ingest.worker import IngestWorker
from app.models import ActualArrival, PredictionSnapshot, Trip, VehiclePosition
from app.timeutil import service_time_to_utc

from tests import fixtures as fx

pytestmark = pytest.mark.db

SPEED = 5.0  # simulated vehicle runs at 5 m/s (scheduled pace is 400 m / 60 s = 6.7 m/s -> runs late)


class SimClock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class SimFetcher:
    """Serves synthetic GTFS-RT built from the simulated vehicle's true position."""

    def __init__(self, clock, settings, t0):
        self.clock, self.s, self.t0 = clock, settings, t0

    def true_dist(self, at):
        return 30.0 + SPEED * max(0.0, (at - self.t0).total_seconds())

    def fetch(self, url):
        now = self.clock()
        d = self.true_dist(now)
        if url == self.s.vehicles_feed_url:
            if d > fx.STOP_SPACING_M * (fx.N_STOPS - 1) + 50:
                return fx.vehicle_feed(now, [])
            return fx.vehicle_feed(now, [dict(id="V1", trip_id="T1", lat=fx.LAT + 0.0001, lon=fx.lon_at(d), speed=SPEED,
                                              seq=int(d // fx.STOP_SPACING_M) + 1)])
        stops = []
        for i in range(fx.N_STOPS):
            remaining = i * fx.STOP_SPACING_M - 20 - d
            if remaining > 0:
                # "official" estimate: true remaining time, but assumes a slightly too-high speed
                stops.append((i + 1, now.timestamp() + remaining / (SPEED * 1.25)))
        return fx.trip_update_feed(now, [dict(trip_id="T1", vehicle_id="V1", stops=stops)] if stops else [])


@pytest.fixture(scope="module")
def loaded(Session, tmp_path_factory):
    z = tmp_path_factory.mktemp("gtfs") / "feed.zip"
    z.write_bytes(fx.gtfs_zip_bytes())
    with Session() as s, s.begin():
        summary = load_static_gtfs(s, z, ["504"], source_url="test")
    with Session() as s, s.begin():
        again = load_static_gtfs(s, z, ["504"], source_url="test")
    return summary, again


def test_static_load_is_filtered_and_idempotent(loaded, Session):
    summary, again = loaded
    assert summary["status"] == "loaded" and summary["trips"] == 2 and summary["stops"] == fx.N_STOPS
    assert again["status"] == "unchanged"
    with Session() as s:
        assert s.scalar(select(func.count()).select_from(Trip)) == 2  # route 99 filtered out


@pytest.fixture(scope="module")
def simulated(loaded, Session, tmp_path_factory):
    settings = Settings(database_url="unused", routes="504", snapshot_horizons_min="1,2,3,4,5",
                        model_dir=str(tmp_path_factory.mktemp("models")))
    t0 = service_time_to_utc(fx.SERVICE_DATE, fx.TRIP_START_SECS)
    clock = SimClock(t0)
    fetcher = SimFetcher(clock, settings, t0)
    w = IngestWorker(settings, Session, fetcher=fetcher, clock=clock)
    w.startup()
    summaries = []
    for _ in range(int(400 / 20)):
        summaries.append(w.poll_once())
        clock.t += timedelta(seconds=20)
    repeat = w.poll_once()  # same clock -> same observation timestamps -> must not duplicate
    clock.t += timedelta(minutes=15)
    arrivals = w.run_arrival_inference()
    return dict(w=w, summaries=summaries, repeat=repeat, arrivals=arrivals, fetcher=fetcher, t0=t0)


def test_polls_store_positions_without_duplicates(simulated, Session):
    with Session() as s:
        n = s.scalar(select(func.count()).select_from(VehiclePosition))
        n_dist = s.scalar(select(func.count(VehiclePosition.dist_along_m)))
    assert n == sum(x["new_positions"] for x in simulated["summaries"]) + simulated["repeat"]["new_positions"]
    assert simulated["repeat"]["new_positions"] == 0 or n > 0
    assert n_dist == n  # every simulated fix is on-route
    with Session() as s:
        dupes = s.execute(text("SELECT count(*) FROM (SELECT vehicle_id, observed_at FROM vehicle_positions "
                               "GROUP BY 1,2 HAVING count(*) > 1) d")).scalar()
    assert dupes == 0


def test_actual_arrivals_match_simulated_truth(simulated, Session):
    f, t0 = simulated["fetcher"], simulated["t0"]
    with Session() as s:
        rows = s.execute(select(ActualArrival).order_by(ActualArrival.stop_sequence)).scalars().all()
    assert len(rows) >= 3
    last_seq = fx.N_STOPS
    for r in rows:
        target = (r.stop_sequence - 1) * fx.STOP_SPACING_M - 20
        truth = t0 + timedelta(seconds=(target - 30.0) / SPEED)
        # At the terminal stop, fixes beyond the end of the shape are clamped to its end, which biases the
        # interpolation late by up to a few seconds (documented limitation); interior stops are exact.
        tol = 6.0 if r.stop_sequence == last_seq else 1.0
        assert abs((r.actual_arrival - truth).total_seconds()) < tol
        assert r.confidence == "high" and r.delay_seconds is not None


def test_snapshots_capture_all_methods_and_get_labelled(simulated, Session):
    with Session() as s:
        snaps = s.execute(select(PredictionSnapshot)).scalars().all()
    assert snaps, "expected snapshots when official ETAs crossed horizons"
    keys = {(p.trip_id, p.stop_sequence, p.horizon_min) for p in snaps}
    assert len(keys) == len(snaps)  # one snapshot per (trip, stop, horizon)
    for p in snaps:
        assert p.stop_id.startswith("P")  # mapped to static stop_id via stop_sequence, not RT stop_id
        assert p.scheduled_arrival is not None and p.baseline_predicted_arrival is not None
        assert p.features["official_eta_s"] is not None
    assert any(p.actual_arrival is not None for p in snaps)
    assert simulated["arrivals"]["snapshots_filled"] > 0


def test_api_endpoints(simulated, Session, db_url):
    from app.api import main
    from app.api.services import AppState
    from app.db import get_session

    def _session():
        with Session() as s:
            yield s

    main.app.dependency_overrides[get_session] = _session
    with TestClient(main.app) as c:
        main.app.state.s = AppState(["504"], simulated["w"].s.model_dir)
        assert c.get("/api/routes").json()[0]["route_id"] == "504"
        stops = c.get("/api/routes/504/stops").json()
        assert [x["stop_id"] for x in stops] == [f"P{i}" for i in range(fx.N_STOPS)]
        shape = c.get("/api/routes/504/shape").json()
        assert len(shape) == 1 and len(shape[0]["points"]) > 10
        ev = c.get("/api/evaluation", params={"route_id": "504", "days": 365}).json()
        assert ev["n_labelled"] > 0
        assert all("official_ttc" in h["methods"] for h in ev["all_methods"])
        stats = c.get("/api/stats/collection").json()
        assert stats["actual_arrivals"] >= 3 and stats["positions_total"] > 0
        assert c.get("/api/stops/NOPE/arrivals").status_code == 404
        assert c.get("/api/stops/P3/arrivals").status_code == 200
        assert c.get("/api/health").json()["database"] is True
    main.app.dependency_overrides.clear()
