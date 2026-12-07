"""Retention: move old raw GPS history out of the hot table into compressed daily CSV files.

Derived data (actual_arrivals, prediction_snapshots, stats) is kept in the database; only the raw
vehicle_positions table grows without bound (~150k rows/day for route 504), so that is what we archive.
"""
from __future__ import annotations

import gzip
from datetime import timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.timeutil import utcnow


def archive_positions(Session: sessionmaker[Session], older_than_days: int, out_dir: str) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cutoff = utcnow() - timedelta(days=older_than_days)
    written, deleted = [], 0
    with Session() as session:
        days = session.execute(
            text("SELECT DISTINCT (observed_at AT TIME ZONE 'UTC')::date AS d FROM vehicle_positions "
                 "WHERE observed_at < :c ORDER BY d"), {"c": cutoff}
        ).scalars().all()
    for d in days:
        with Session() as session, session.begin():
            params = {"d": d, "c": cutoff}
            where = "(observed_at AT TIME ZONE 'UTC')::date = :d AND observed_at < :c"
            path = out / f"vehicle_positions_{d.isoformat()}.csv.gz"
            with gzip.open(path, "at", newline="") as f:
                first = not path.exists() or path.stat().st_size == 0
                for i, chunk in enumerate(pd.read_sql(text(f"SELECT * FROM vehicle_positions WHERE {where} ORDER BY id"),
                                                      session.connection(), params=params, chunksize=100_000)):
                    chunk.to_csv(f, index=False, header=first and i == 0)
            deleted += session.execute(text(f"DELETE FROM vehicle_positions WHERE {where}"), params).rowcount
            written.append(str(path))
    return {"files": written, "deleted_rows": deleted}
