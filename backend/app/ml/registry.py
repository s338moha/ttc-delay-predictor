"""Loads the current trained model from disk and hot-reloads it when `train` publishes a new one."""
from __future__ import annotations

import logging
from pathlib import Path

import joblib
import numpy as np

from app.ml.features import features_frame

log = logging.getLogger(__name__)
CURRENT = "current.joblib"


class ModelRegistry:
    def __init__(self, model_dir: str | Path):
        self.path = Path(model_dir) / CURRENT
        self.artifact: dict | None = None
        self._mtime: float | None = None

    def maybe_reload(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            return
        if mtime == self._mtime:
            return
        try:
            self.artifact = joblib.load(self.path)
            self._mtime = mtime
            log.info("Loaded model %s", self.version)
        except Exception:  # a half-written file must never crash ingestion
            log.exception("Failed to load model from %s", self.path)

    @property
    def version(self) -> str | None:
        return self.artifact["version"] if self.artifact else None

    @property
    def metadata(self) -> dict | None:
        if not self.artifact:
            return None
        return {k: v for k, v in self.artifact.items() if k not in ("model", "q_low", "q_high")}

    def predict(self, feature_rows: list[dict]) -> list[tuple[float, float | None, float | None]] | None:
        """Seconds-until-arrival (point, lower, upper) for each row, or None if no model is trained yet."""
        if not self.artifact or not feature_rows:
            return None
        X = features_frame(feature_rows)
        point = np.clip(self.artifact["model"].predict(X), 0, None)
        lo = hi = None
        if self.artifact.get("q_low") is not None and self.artifact.get("q_high") is not None:
            lo = np.clip(self.artifact["q_low"].predict(X), 0, None)
            hi = np.clip(self.artifact["q_high"].predict(X), 0, None)
            lo, hi = np.minimum(lo, point), np.maximum(hi, point)
        return [
            (float(point[i]), float(lo[i]) if lo is not None else None, float(hi[i]) if hi is not None else None)
            for i in range(len(point))
        ]
