"""Pure unit tests (no database)."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
import requests

from app.arrivals import ARRIVAL_RADIUS_M, infer_trip_arrivals
from app.geo import ShapeGeometry, haversine_m
from app.gtfs.cache import TripPlan
from app.ingest.fetch import FeedError, FeedFetcher
from app.ingest.realtime import parse_trip_updates, parse_vehicle_positions
from app.ml.features import FEATURE_NAMES, StatsSource, VehicleState, compute_features, features_frame
from app.ml.metrics import error_metrics, paired_bootstrap_mae
from app.ml.train import chronological_split
from app.timeutil import UTC, TORONTO, infer_service_date, parse_gtfs_time, service_time_to_utc

from tests import fixtures as fx


# ----------------------------------------------------------------------------- time


def test_parse_gtfs_time_past_midnight():
    assert parse_gtfs_time("25:13:07") == 25 * 3600 + 13 * 60 + 7


def test_service_time_uses_noon_minus_12h_on_dst_change():
    # 2026-11-01 is the DST -> EST changeover in Toronto. GTFS 12:00:00 must be local noon (EST = UTC-5).
    assert service_time_to_utc(date(2026, 11, 1), 12 * 3600) == datetime(2026, 11, 1, 17, 0, tzinfo=UTC)


def test_infer_service_date_for_after_midnight_trip():
    observed = datetime(2026, 11, 8, 0, 40, tzinfo=TORONTO).astimezone(UTC)
    assert infer_service_date(24 * 3600 + 30 * 60, observed) == date(2026, 11, 7)
    assert infer_service_date(8 * 3600, datetime(2026, 11, 8, 8, 5, tzinfo=TORONTO)) == date(2026, 11, 8)


# ----------------------------------------------------------------------------- geometry


def _line_shape(length=1600.0, n=17):
    d = np.linspace(0, length, n)
    return ShapeGeometry(np.full(n, fx.LAT), np.array([fx.lon_at(x) for x in d]), d)


def test_projection_on_straight_shape():
    shape = _line_shape()
    dist, off = shape.project(fx.LAT + 0.0005, fx.lon_at(733.0))  # ~55 m north of the line
    assert dist == pytest.approx(733.0, abs=2.0)
    assert off == pytest.approx(haversine_m(fx.LAT, 0, fx.LAT + 0.0005, 0), abs=1.0)


def test_projection_hint_restricts_window():
    # A shape that goes out and comes back on itself: the hint decides which leg we're on.
    d = np.array([0, 500, 1000, 1500, 2000.0])
    lons = np.array([fx.lon_at(x) for x in (0, 500, 1000, 500, 0)])
    lats = np.array([fx.LAT, fx.LAT, fx.LAT, fx.LAT + 0.0001, fx.LAT + 0.0001])
    shape = ShapeGeometry(lats, lons, d)
    on_return, _ = shape.project(fx.LAT + 0.00005, fx.lon_at(500), hint_m=1400)
    assert on_return > 1000


# ----------------------------------------------------------------------------- realtime parsing


NOW = datetime(2026, 11, 4, 13, 0, tzinfo=UTC)


def test_vehicle_parsing_validates_and_dedupes():
    ts = NOW.timestamp()
    feed = fx.vehicle_feed(NOW, [
        dict(id="A", trip_id="T1", lat=fx.LAT, lon=fx.LON0, speed=5.0, ts=ts - 30),
        dict(id="A", trip_id="T1", lat=fx.LAT, lon=fx.LON0, speed=5.0, ts=ts - 10),   # newer duplicate wins
        dict(id="B", trip_id="T2", lat=0.0, lon=0.0),                                 # null island
        dict(id="C", trip_id="T3", lat=fx.LAT, lon=fx.LON0, ts=ts - 7200),            # stale
        dict(id="D", trip_id="T4", lat=fx.LAT, lon=fx.LON0, ts=ts + 600),             # future
        dict(id="E", trip_id="T5", lat=fx.LAT, lon=fx.LON0, route_id="99"),           # other route
        dict(id="F", trip_id="T6", lat=fx.LAT, lon=fx.LON0, speed=99.0),              # absurd speed
    ])
    obs, rejected = parse_vehicle_positions(feed, ["504"], NOW)
    by_id = {o.vehicle_id: o for o in obs}
    assert set(by_id) == {"A", "F"}
    assert by_id["A"].observed_at.timestamp() == ts - 10
    assert by_id["F"].speed_mps is None
    assert rejected["out_of_bounds"] == 1 and rejected["stale"] == 1 and rejected["future_timestamp"] == 1
    assert rejected["duplicate_in_feed"] == 1


def test_trip_update_parsing_skips_canceled_and_implausible():
    t = NOW.timestamp()
    feed = fx.trip_update_feed(NOW, [
        dict(trip_id="T1", vehicle_id="A", stops=[(2, t + 60), (3, t + 120), (4, t + 86400)]),
        dict(trip_id="T2", vehicle_id="B", stops=[(2, t + 60)], canceled=True),
    ])
    etas, rejected = parse_trip_updates(feed, ["504"], NOW)
    assert sorted(e.stop_sequence for e in etas) == [2, 3]
    assert rejected["trip_canceled"] == 1 and rejected["implausible_time"] == 1


# ----------------------------------------------------------------------------- fetch retries


class _Resp:
    def __init__(self, status, content=b""):
        self.status_code, self.content = status, content


class _FakeSession:
    def __init__(self, responses):
        self.responses, self.calls, self.headers = list(responses), 0, {}

    def get(self, url, timeout):
        self.calls += 1
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_fetch_retries_transient_errors_then_succeeds():
    good = fx.vehicle_feed(NOW, []).SerializeToString()
    sess = _FakeSession([_Resp(503), requests.ConnectionError("boom"), _Resp(200, good)])
    sleeps = []
    msg = FeedFetcher(max_retries=3, session=sess, sleep=sleeps.append).fetch("http://x")
    assert msg.header.gtfs_realtime_version == "2.0"
    assert sess.calls == 3 and sleeps == [1.0, 2.0]


def test_fetch_does_not_retry_client_errors():
    sess = _FakeSession([_Resp(404)])
    with pytest.raises(FeedError):
        FeedFetcher(max_retries=3, session=sess, sleep=lambda s: None).fetch("http://x")
    assert sess.calls == 1


# ----------------------------------------------------------------------------- arrival inference


def _plan(n=5, spacing=400.0):
    return TripPlan(
        trip_id="T1", route_id="504", direction_id=0, shape_id="S1", headsign="East",
        seqs=np.arange(1, n + 1), stop_ids=[f"P{i}" for i in range(n)],
        arr_secs=np.array([8 * 3600 + 60 * i for i in range(n)], dtype=float),
        dists=np.arange(n) * spacing,
    )


def test_arrival_interpolation_exact_for_constant_speed():
    plan = _plan()
    t0, speed = 1_000_000.0, 8.0
    times = t0 + np.arange(0, 260, 20.0)  # ends at 1930 m, past the last stop (1600 m)
    dists = 10.0 + speed * (times - t0)
    est = infer_trip_arrivals(times, dists, plan)
    assert [e.stop_index for e in est] == [1, 2, 3, 4]  # stop 0 (at 0 m) was already passed when tracking began
    for e in est:
        expected = t0 + (plan.dists[e.stop_index] - ARRIVAL_RADIUS_M - 10.0) / speed
        assert e.arrival_epoch == pytest.approx(expected, abs=1e-6)
        assert e.confidence == "high"


def test_arrival_ignores_backwards_jitter_and_large_gaps():
    plan = _plan()
    times = np.array([0, 20, 40, 60, 300, 320.0])
    dists = np.array([100, 390, 370, 420, 1250, 1300.0])  # jitter backwards at t=40; 240 s gap afterwards
    est = {e.stop_index: e for e in infer_trip_arrivals(times, dists, plan)}
    assert 1 in est and est[1].arrival_epoch < 40  # arrival not delayed by the backwards fix
    assert 2 not in est and 3 not in est           # bracketed by a 240 s gap -> rejected


# ----------------------------------------------------------------------------- features


class _Stats(StatsSource):
    def delay(self, *a):
        return 42.0

    def speed(self, *a):
        return 5.0


def test_features_are_consistent():
    plan = _plan()
    sdate = date(2026, 11, 4)
    at = service_time_to_utc(sdate, 8 * 3600 + 90)
    vs = VehicleState("A", "T1", sdate, fx.LAT, fx.LON0, dist_along_m=200.0, speed_mps=0.2, recent_speed_mps=4.0,
                      current_stop_sequence=2, current_status="IN_TRANSIT_TO", observed_at=at - timedelta(seconds=10))
    feats, extra = compute_features(at=at, vehicle=vs, plan=plan, target_idx=3, service_date=sdate,
                                    official_arrival=at + timedelta(seconds=150), stats=_Stats())
    assert set(feats) == set(FEATURE_NAMES)
    assert feats["dist_remaining_m"] == pytest.approx(1000.0)
    assert feats["stops_remaining"] == 2
    assert feats["official_eta_s"] == pytest.approx(150)
    assert feats["is_stopped"] == 1.0
    assert feats["obs_age_s"] == pytest.approx(10)
    # scheduled time at 200 m is 08:00:30, observed 08:01:20 -> 50 s late
    assert feats["schedule_deviation_s"] == pytest.approx(50)
    assert feats["hist_speed_mps"] == 5.0 and feats["hist_delay_target_s"] == 42.0
    # baseline uses historical speed: 1000 m / 5 m/s = 200 s after the fix
    assert extra["baseline_arrival"] == vs.observed_at + timedelta(seconds=200)
    frame = features_frame([feats, {**feats, "speed_now_mps": None}])
    assert list(frame.columns) == FEATURE_NAMES and np.isnan(frame.speed_now_mps.iloc[1])


# ----------------------------------------------------------------------------- metrics + split


def test_error_metrics():
    m = error_metrics([60, -60, 120, -120])
    assert m["mae_s"] == 90 and m["bias_s"] == 0
    assert m["rmse_s"] == pytest.approx(np.sqrt((3600 * 2 + 14400 * 2) / 4))
    assert m["within_60s_pct"] == 50


def test_bootstrap_detects_clear_improvement():
    rng = np.random.default_rng(1)
    groups = np.repeat(np.arange(200), 5)
    ref = rng.normal(0, 120, len(groups))
    model = ref * 0.5
    res = paired_bootstrap_mae(model, ref, groups, n_boot=300)
    assert res["improvement_pct"] == pytest.approx(50, abs=1)
    assert res["improvement_pct_ci95"][0] > 40


def test_chronological_split_has_no_time_leakage():
    rows = []
    start = datetime(2026, 11, 1, tzinfo=UTC)
    for day in range(10):
        for trip in range(5):
            for k in range(3):
                rows.append(dict(service_date=date(2026, 11, 1 + day), trip_instance=f"{day}-{trip}",
                                 snapshot_at=start + timedelta(days=day, minutes=trip * 30 + k)))
    df = pd.DataFrame(rows)
    split = chronological_split(df)
    assert set(split) == {"train", "val", "test"}
    assert df[split == "train"].snapshot_at.max() < df[split == "val"].snapshot_at.min()
    assert df[split == "val"].snapshot_at.max() < df[split == "test"].snapshot_at.min()
    assert df.assign(s=split).groupby("trip_instance").s.nunique().max() == 1
