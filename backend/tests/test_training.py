"""Training pipeline on a synthetic dataset (test-only; never used for any accuracy claim).

The synthetic 'official' estimate has a systematic, learnable bias (it ignores schedule lateness), so a
correctly wired pipeline must (a) beat it on held-out data and (b) publish a loadable model artifact.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from app.config import Settings
from app.ml import train as train_mod
from app.ml.features import FEATURE_NAMES
from app.ml.registry import ModelRegistry
from app.timeutil import UTC


def _synthetic(n_days=8, trips_per_day=40, seed=0):
    rng = np.random.default_rng(seed)
    rows = []
    for d in range(n_days):
        sdate = date(2026, 10, 1) + timedelta(days=d)
        for t in range(trips_per_day):
            lateness = rng.normal(120, 90)
            for h in (2, 5, 10, 15):
                at = datetime(2026, 10, 1, 12, tzinfo=UTC) + timedelta(days=d, minutes=t * 15)
                true_s = max(20.0, h * 60 + 0.5 * lateness + rng.normal(0, 30))
                official_s = h * 60.0
                f = {k: np.nan for k in FEATURE_NAMES}
                f.update(official_eta_s=official_s, schedule_deviation_s=lateness, dist_remaining_m=h * 300.0,
                         hour_sin=0.0, hour_cos=1.0, dow=float(sdate.weekday()), direction_id=0.0)
                rows.append(dict(
                    route_id="504", trip_id=f"T{t}", service_date=sdate, stop_sequence=10, horizon_min=h,
                    snapshot_at=at, actual_arrival=at + timedelta(seconds=true_s),
                    official_predicted_arrival=at + timedelta(seconds=official_s),
                    scheduled_arrival=at + timedelta(seconds=official_s - lateness),
                    baseline_predicted_arrival=at + timedelta(seconds=h * 300.0 / 4.0), **f))
    df = pd.DataFrame(rows)
    df["target_s"] = (df.actual_arrival - df.snapshot_at).dt.total_seconds()
    for name, col in train_mod.BASELINES.items():
        df[f"pred_{name}_s"] = (df[col] - df.snapshot_at).dt.total_seconds()
    df["trip_instance"] = df.trip_id + "|" + df.service_date.astype(str)
    return df


def test_training_beats_biased_baseline_and_publishes(monkeypatch, tmp_path):
    monkeypatch.setattr(train_mod, "load_dataset", lambda Session, rids: _synthetic())
    settings = Settings(database_url="unused", model_dir=str(tmp_path))
    report = train_mod.train(settings, Session=None, min_rows=100)
    s = report["summary"]
    assert s["test_mae_s"]["ml"] < s["test_mae_s"]["official_ttc"]
    assert s["improvement_vs_official_pct_ci95"][0] > 0
    assert s["service_days"]["test"] >= 1 and s["rows"]["test"] > 0
    reg = ModelRegistry(tmp_path)
    reg.maybe_reload()
    assert reg.version == s["model_version"]
    out = reg.predict([{k: 60.0 for k in FEATURE_NAMES}])
    assert out and out[0][0] >= 0


def test_training_refuses_with_too_little_data(monkeypatch, tmp_path):
    monkeypatch.setattr(train_mod, "load_dataset", lambda Session, rids: _synthetic(n_days=1, trips_per_day=2))
    settings = Settings(database_url="unused", model_dir=str(tmp_path))
    try:
        train_mod.train(settings, Session=None, min_rows=1000)
    except train_mod.InsufficientDataError:
        return
    raise AssertionError("expected InsufficientDataError")
