"""Error metrics and a cluster (trip-level) paired bootstrap for comparing two predictors.

Errors are signed seconds: predicted - actual (positive = predicted too late).
"""
from __future__ import annotations

import numpy as np


def error_metrics(err_s) -> dict:
    e = np.asarray(err_s, dtype=float)
    e = e[~np.isnan(e)]
    if len(e) == 0:
        return {"n": 0}
    ae = np.abs(e)
    return {
        "n": int(len(e)),
        "mae_s": float(ae.mean()),
        "rmse_s": float(np.sqrt((e**2).mean())),
        "median_ae_s": float(np.median(ae)),
        "p90_ae_s": float(np.percentile(ae, 90)),
        "bias_s": float(e.mean()),
        "within_60s_pct": float((ae <= 60).mean() * 100),
        "within_120s_pct": float((ae <= 120).mean() * 100),
    }


def paired_bootstrap_mae(err_model, err_reference, groups, n_boot: int = 1000, seed: int = 0) -> dict:
    """Bootstrap CI for the MAE improvement of `model` over `reference` on the same rows.

    Rows from the same trip are strongly correlated, so we resample whole trips (cluster bootstrap)
    rather than individual rows; resampling rows would produce over-confident intervals.
    """
    a = np.abs(np.asarray(err_model, dtype=float))
    b = np.abs(np.asarray(err_reference, dtype=float))
    g = np.asarray(groups)
    ok = ~(np.isnan(a) | np.isnan(b))
    a, b, g = a[ok], b[ok], g[ok]
    if len(a) == 0:
        return {"n": 0}
    uniq, inv = np.unique(g, return_inverse=True)
    k = len(uniq)
    sum_a = np.bincount(inv, weights=a, minlength=k)
    sum_b = np.bincount(inv, weights=b, minlength=k)
    cnt = np.bincount(inv, minlength=k).astype(float)
    rng = np.random.default_rng(seed)
    diffs, pcts = np.empty(n_boot), np.empty(n_boot)
    for i in range(n_boot):
        idx = rng.integers(0, k, k)
        n = cnt[idx].sum()
        ma, mb = sum_a[idx].sum() / n, sum_b[idx].sum() / n
        diffs[i] = mb - ma
        pcts[i] = (mb - ma) / mb * 100 if mb > 0 else 0.0
    mae_a, mae_b = a.mean(), b.mean()
    return {
        "n_rows": int(len(a)),
        "n_trips": int(k),
        "mae_model_s": float(mae_a),
        "mae_reference_s": float(mae_b),
        "improvement_s": float(mae_b - mae_a),
        "improvement_pct": float((mae_b - mae_a) / mae_b * 100) if mae_b > 0 else 0.0,
        "improvement_pct_ci95": [float(np.percentile(pcts, 2.5)), float(np.percentile(pcts, 97.5))],
        "improvement_s_ci95": [float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5))],
    }
