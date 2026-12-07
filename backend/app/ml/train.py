"""Model training and offline evaluation.

Training rows are prediction snapshots whose actual arrival is known (high/medium confidence). Each row
holds the feature vector exactly as computed live, and the target is seconds from snapshot to actual
arrival.

Protocol
--------
1. Chronological split. Trip instances are ordered in time and assigned to train / validation / test
   (70/15/15). With >= 5 distinct service days the split is on day boundaries. No shuffling, so the
   model is never trained on the future, and a single trip never spans two splits.
2. Baselines (no learning): scheduled time, official TTC estimate, and a historical-speed ETA.
3. Candidates: Random Forest, HistGradientBoosting (L1 loss), XGBoost (L1 loss). The winner is picked
   by validation MAE only. The test set is touched once, at the end.
4. The winner is refit on train+val and scored on test against every baseline, overall and per horizon,
   with a trip-clustered bootstrap 95% CI for the improvement over the official TTC estimate.
5. Prediction intervals (10th-90th percentile quantile models) are published only if their empirical
   test coverage is within 10 points of the nominal 80%.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.pipeline import make_pipeline
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker
from xgboost import XGBRegressor

from app.config import Settings
from app.ml.features import FEATURE_NAMES, features_frame
from app.ml.metrics import error_metrics, paired_bootstrap_mae
from app.timeutil import utcnow

log = logging.getLogger(__name__)

BASELINES = {
    "scheduled": "scheduled_arrival",
    "official_ttc": "official_predicted_arrival",
    "historical_speed_eta": "baseline_predicted_arrival",
}


class InsufficientDataError(RuntimeError):
    pass


_DATASET_SQL = text(
    """
    SELECT id, route_id, trip_id, service_date, stop_sequence, horizon_min, snapshot_at,
           official_predicted_arrival, scheduled_arrival, baseline_predicted_arrival,
           actual_arrival, features
    FROM prediction_snapshots
    WHERE actual_arrival IS NOT NULL AND actual_confidence IN ('high', 'medium')
      AND route_id = ANY(:rids)
    ORDER BY snapshot_at
    """
)


def _secs_between(later: pd.Series, earlier: pd.Series) -> np.ndarray:
    return (pd.to_datetime(later, utc=True) - pd.to_datetime(earlier, utc=True)).dt.total_seconds().to_numpy()


def load_dataset(Session: sessionmaker[Session], route_ids: list[str]) -> pd.DataFrame:
    parts = []
    with Session() as session:
        for chunk in pd.read_sql(_DATASET_SQL, session.connection(), params={"rids": route_ids}, chunksize=50_000):
            feats = features_frame(chunk.pop("features").tolist()).astype(np.float32)
            chunk = chunk.reset_index(drop=True)
            parts.append(pd.concat([chunk, feats], axis=1))
    if not parts:
        return pd.DataFrame()
    df = pd.concat(parts, ignore_index=True)
    df["target_s"] = _secs_between(df.actual_arrival, df.snapshot_at)
    for name, col in BASELINES.items():
        df[f"pred_{name}_s"] = _secs_between(df[col], df.snapshot_at)
    df["trip_instance"] = df.trip_id.astype(str) + "|" + df.service_date.astype(str)
    return df


def chronological_split(df: pd.DataFrame, val_frac: float = 0.15, test_frac: float = 0.15) -> pd.Series:
    """Return a Series of 'train' / 'val' / 'test' labels aligned with df."""
    dates = sorted(df.service_date.unique())
    if len(dates) >= 5:
        n = len(dates)
        n_test = max(1, round(n * test_frac))
        n_val = max(1, round(n * val_frac))
        test_d, val_d = set(dates[n - n_test:]), set(dates[n - n_test - n_val : n - n_test])
        return df.service_date.map(lambda d: "test" if d in test_d else "val" if d in val_d else "train")
    starts = df.groupby("trip_instance").snapshot_at.min().sort_values()
    frac = np.arange(1, len(starts) + 1) / len(starts)
    label = pd.Series(np.where(frac > 1 - test_frac, "test", np.where(frac > 1 - test_frac - val_frac, "val", "train")),
                      index=starts.index)
    return df.trip_instance.map(label)


def _imputed(model):
    """Median-impute + missingness indicators. Some features (e.g. historical stats during the first
    days of collection) can be entirely missing; sklearn's binning/trees cannot fit all-NaN columns."""
    return make_pipeline(SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True), model)


def candidate_models() -> dict:
    return {
        "random_forest": _imputed(
            RandomForestRegressor(n_estimators=300, min_samples_leaf=5, max_features=0.5, n_jobs=-1, random_state=0)
        ),
        "hist_gradient_boosting": _imputed(HistGradientBoostingRegressor(
            loss="absolute_error", learning_rate=0.05, max_iter=500, min_samples_leaf=20, random_state=0
        )),
        "xgboost": XGBRegressor(
            objective="reg:absoluteerror", n_estimators=600, learning_rate=0.05, max_depth=6, subsample=0.8,
            colsample_bytree=0.8, min_child_weight=5, n_jobs=-1, random_state=0,
        ),
    }


def _by_horizon(df: pd.DataFrame, pred_cols: dict[str, str], horizons: list[int]) -> dict:
    out = {}
    for h in horizons:
        sub = df[df.horizon_min == h]
        out[str(h)] = {m: error_metrics(sub[c] - sub.target_s) for m, c in pred_cols.items()}
    return out


def train(settings: Settings, Session: sessionmaker[Session], min_rows: int = 2000, publish: bool = True) -> dict:
    df = load_dataset(Session, settings.route_ids)
    if len(df) < min_rows:
        raise InsufficientDataError(
            f"Only {len(df)} labelled snapshots (need {min_rows}). Let the worker collect more data first."
        )
    df["split"] = chronological_split(df)
    tr, va, te = (df[df.split == s] for s in ("train", "val", "test"))
    if min(len(tr), len(va), len(te)) == 0:
        raise InsufficientDataError("Not enough distinct trips to form train/val/test splits")
    log.info("Rows: train=%d val=%d test=%d", len(tr), len(va), len(te))

    X = lambda d: d[FEATURE_NAMES]  # noqa: E731
    val_scores = {}
    for name, model in candidate_models().items():
        model.fit(X(tr), tr.target_s)
        val_scores[name] = error_metrics(model.predict(X(va)) - va.target_s.to_numpy())
        log.info("val %-24s MAE=%.1fs", name, val_scores[name]["mae_s"])
    for name in BASELINES:
        val_scores[f"baseline:{name}"] = error_metrics(va[f"pred_{name}_s"] - va.target_s)
    best = min((k for k in val_scores if not k.startswith("baseline:")), key=lambda k: val_scores[k]["mae_s"])

    trval = pd.concat([tr, va])
    final = candidate_models()[best]
    final.fit(X(trval), trval.target_s)
    te = te.copy()
    te["pred_ml_s"] = final.predict(X(te))

    pred_cols = {"ml": "pred_ml_s", **{n: f"pred_{n}_s" for n in BASELINES}}
    test_overall = {m: error_metrics(te[c] - te.target_s) for m, c in pred_cols.items()}
    test_by_h = _by_horizon(te, pred_cols, settings.eval_horizons)
    vs_official = paired_bootstrap_mae(te.pred_ml_s - te.target_s, te.pred_official_ttc_s - te.target_s, te.trip_instance)
    vs_official_by_h = {
        str(h): paired_bootstrap_mae(s.pred_ml_s - s.target_s, s.pred_official_ttc_s - s.target_s, s.trip_instance, n_boot=500)
        for h in settings.eval_horizons if len(s := te[te.horizon_min == h])
    }

    # Uncertainty: quantile models, kept only if calibrated on held-out data.
    q_low = _imputed(HistGradientBoostingRegressor(loss="quantile", quantile=0.1, learning_rate=0.05, max_iter=400, random_state=0))
    q_high = _imputed(HistGradientBoostingRegressor(loss="quantile", quantile=0.9, learning_rate=0.05, max_iter=400, random_state=0))
    q_low.fit(X(trval), trval.target_s)
    q_high.fit(X(trval), trval.target_s)
    lo, hi = q_low.predict(X(te)), q_high.predict(X(te))
    coverage = float(((te.target_s >= lo) & (te.target_s <= hi)).mean())
    interval_ok = abs(coverage - 0.8) <= 0.10

    sample = te.sample(min(len(te), 4000), random_state=0)
    pi = permutation_importance(final, X(sample), sample.target_s, scoring="neg_mean_absolute_error",
                                n_repeats=5, random_state=0, n_jobs=1)
    importance = sorted(
        ({"feature": f, "mae_increase_s": float(m)} for f, m in zip(FEATURE_NAMES, pi.importances_mean)),
        key=lambda r: -r["mae_increase_s"],
    )

    version = "v" + utcnow().strftime("%Y%m%d-%H%M%S")
    n_test_days = int(te.service_date.nunique())
    ci_low = vs_official.get("improvement_pct_ci95", [0, 0])[0]
    summary = {
        "model_version": version,
        "selected_model": best,
        "rows": {"train": len(tr), "val": len(va), "test": len(te)},
        "service_days": {"train": int(tr.service_date.nunique()), "val": int(va.service_date.nunique()), "test": n_test_days},
        "date_range": [str(df.service_date.min()), str(df.service_date.max())],
        "test_mae_s": {m: round(v.get("mae_s", float("nan")), 1) for m, v in test_overall.items()},
        "improvement_vs_official_pct": round(vs_official.get("improvement_pct", 0.0), 2),
        "improvement_vs_official_pct_ci95": [round(x, 2) for x in vs_official.get("improvement_pct_ci95", [0, 0])],
        "interval_coverage_80": round(coverage, 3),
        "intervals_published": interval_ok,
        # A claim like "X% better than TTC" is only flagged as supported when the CI excludes zero and
        # the test set spans at least 3 service days.
        "claim_supported": bool(ci_low > 0 and n_test_days >= 3),
    }
    report = {
        "summary": summary,
        "validation": val_scores,
        "test_overall": test_overall,
        "test_by_horizon": test_by_h,
        "vs_official": vs_official,
        "vs_official_by_horizon": vs_official_by_h,
        "feature_importance": importance,
        "features": FEATURE_NAMES,
        "trained_at": utcnow().isoformat(),
    }

    if publish:
        out = Path(settings.model_dir)
        out.mkdir(parents=True, exist_ok=True)
        artifact = {
            "version": version, "model_name": best, "feature_names": FEATURE_NAMES, "model": final,
            "q_low": q_low if interval_ok else None, "q_high": q_high if interval_ok else None,
            "trained_at": report["trained_at"], "summary": summary,
        }
        joblib.dump(artifact, out / f"model-{version}.joblib")
        (out / f"report-{version}.json").write_text(json.dumps(report, indent=2, default=str))
        tmp = out / "current.joblib.tmp"
        joblib.dump(artifact, tmp)
        os.replace(tmp, out / "current.joblib")  # atomic swap; worker/API hot-reload on mtime change
        (out / "current_report.json").write_text(json.dumps(report, indent=2, default=str))
        log.info("Published model %s (%s)", version, best)
    return report
