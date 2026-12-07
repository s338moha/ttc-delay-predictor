"""SQLAlchemy ORM models.

Design notes
------------
* Static GTFS tables (routes, stops, trips, stop_times, shape_points) are replaced wholesale when the
  TTC publishes a new feed version. Realtime/history tables deliberately do NOT foreign-key into trips,
  because trips are retired between feed versions while their history must be kept.
* A *trip instance* is (trip_id, service_date): GTFS trip_ids repeat every day they run.
* All timestamps are timezone-aware (TIMESTAMPTZ) and written in UTC.
* vehicle_positions is the large append-only table. It gets a BRIN index on observed_at (tiny, ideal
  for time-ordered appends), a unique key for de-duplication, and a btree on the trip instance for the
  arrival-inference job.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

TS = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


# --------------------------------------------------------------------------- static GTFS


class GtfsFeed(Base):
    __tablename__ = "gtfs_feeds"
    feed_version: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_url: Mapped[str] = mapped_column(Text)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    loaded_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class Route(Base):
    __tablename__ = "routes"
    route_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    short_name: Mapped[str] = mapped_column(String(32))
    long_name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    route_type: Mapped[int] = mapped_column(SmallInteger)
    color: Mapped[str | None] = mapped_column(String(6))
    text_color: Mapped[str | None] = mapped_column(String(6))


class Stop(Base):
    __tablename__ = "stops"
    stop_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    stop_code: Mapped[str | None] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(255))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)


class RouteStop(Base):
    """Canonical ordered stop list per route direction (from the most common shape)."""

    __tablename__ = "route_stops"
    route_id: Mapped[str] = mapped_column(ForeignKey("routes.route_id", ondelete="CASCADE"), primary_key=True)
    direction_id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    stop_id: Mapped[str] = mapped_column(ForeignKey("stops.stop_id", ondelete="CASCADE"), primary_key=True)
    stop_order: Mapped[int] = mapped_column(Integer)
    dist_along_m: Mapped[float | None] = mapped_column(Float)
    shape_id: Mapped[str] = mapped_column(String(64))
    headsign: Mapped[str | None] = mapped_column(String(255))


class ShapePoint(Base):
    __tablename__ = "shape_points"
    shape_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    dist_m: Mapped[float | None] = mapped_column(Float)


class Trip(Base):
    __tablename__ = "trips"
    trip_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    route_id: Mapped[str] = mapped_column(ForeignKey("routes.route_id", ondelete="CASCADE"), index=True)
    service_id: Mapped[str] = mapped_column(String(64))
    direction_id: Mapped[int] = mapped_column(SmallInteger)
    headsign: Mapped[str | None] = mapped_column(String(255))
    shape_id: Mapped[str | None] = mapped_column(String(64))
    block_id: Mapped[str | None] = mapped_column(String(64))
    feed_version: Mapped[str] = mapped_column(String(64))


class StopTime(Base):
    """Scheduled arrivals. Times are seconds after service-day 'noon minus 12h' (may exceed 86400)."""

    __tablename__ = "stop_times"
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.trip_id", ondelete="CASCADE"), primary_key=True)
    stop_sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    stop_id: Mapped[str] = mapped_column(ForeignKey("stops.stop_id", ondelete="CASCADE"))
    arrival_secs: Mapped[int] = mapped_column(Integer)
    departure_secs: Mapped[int] = mapped_column(Integer)
    dist_along_m: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (Index("ix_stop_times_stop_id", "stop_id"),)


# --------------------------------------------------------------------------- realtime + history


class Vehicle(Base):
    """Latest known state per vehicle (one row each, upserted every poll)."""

    __tablename__ = "vehicles"
    vehicle_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    route_id: Mapped[str | None] = mapped_column(String(32), index=True)
    trip_id: Mapped[str | None] = mapped_column(String(64))
    service_date: Mapped[date | None] = mapped_column(Date)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    bearing: Mapped[float | None] = mapped_column(Float)
    speed_mps: Mapped[float | None] = mapped_column(Float)
    recent_speed_mps: Mapped[float | None] = mapped_column(Float)
    dist_along_m: Mapped[float | None] = mapped_column(Float)
    current_stop_sequence: Mapped[int | None] = mapped_column(Integer)
    current_status: Mapped[str | None] = mapped_column(String(16))
    observed_at: Mapped[datetime] = mapped_column(TS)
    updated_at: Mapped[datetime] = mapped_column(TS)


class VehiclePosition(Base):
    __tablename__ = "vehicle_positions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[str] = mapped_column(String(32))
    route_id: Mapped[str | None] = mapped_column(String(32))
    trip_id: Mapped[str | None] = mapped_column(String(64))
    service_date: Mapped[date | None] = mapped_column(Date)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    bearing: Mapped[float | None] = mapped_column(Float)
    speed_mps: Mapped[float | None] = mapped_column(Float)
    dist_along_m: Mapped[float | None] = mapped_column(Float)
    current_stop_sequence: Mapped[int | None] = mapped_column(Integer)
    current_status: Mapped[str | None] = mapped_column(String(16))
    observed_at: Mapped[datetime] = mapped_column(TS)
    ingested_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("vehicle_id", "observed_at", name="uq_vehicle_positions_vehicle_observed"),
        Index("ix_vehicle_positions_trip_instance", "trip_id", "service_date", "observed_at"),
        Index("ix_vehicle_positions_observed_brin", "observed_at", postgresql_using="brin"),
    )


class OfficialEtaLatest(Base):
    """Most recent official TTC arrival estimate per (trip, stop). Small, constantly overwritten."""

    __tablename__ = "official_eta_latest"
    trip_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    stop_sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    stop_id: Mapped[str | None] = mapped_column(String(32), index=True)  # static-GTFS stop_id
    route_id: Mapped[str] = mapped_column(String(32))
    vehicle_id: Mapped[str | None] = mapped_column(String(32))
    predicted_arrival: Mapped[datetime] = mapped_column(TS)
    feed_timestamp: Mapped[datetime] = mapped_column(TS)
    updated_at: Mapped[datetime] = mapped_column(TS)


class PredictionSnapshot(Base):
    """Predictions from every method, frozen when the official ETA crosses a horizon (e.g. 5 min).

    The `features` column stores the exact feature vector the ML model saw (or would have seen) at
    that instant, so training uses identical feature code to live serving (no train/serve skew) and
    only information that was available at prediction time (no leakage).
    """

    __tablename__ = "prediction_snapshots"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    route_id: Mapped[str] = mapped_column(String(32))
    direction_id: Mapped[int | None] = mapped_column(SmallInteger)
    trip_id: Mapped[str] = mapped_column(String(64))
    service_date: Mapped[date] = mapped_column(Date)
    stop_sequence: Mapped[int] = mapped_column(Integer)
    stop_id: Mapped[str] = mapped_column(String(32))
    vehicle_id: Mapped[str | None] = mapped_column(String(32))
    horizon_min: Mapped[int] = mapped_column(SmallInteger)
    snapshot_at: Mapped[datetime] = mapped_column(TS)
    official_predicted_arrival: Mapped[datetime] = mapped_column(TS)
    scheduled_arrival: Mapped[datetime | None] = mapped_column(TS)
    baseline_predicted_arrival: Mapped[datetime | None] = mapped_column(TS)
    ml_predicted_arrival: Mapped[datetime | None] = mapped_column(TS)
    ml_lower: Mapped[datetime | None] = mapped_column(TS)
    ml_upper: Mapped[datetime | None] = mapped_column(TS)
    model_version: Mapped[str | None] = mapped_column(String(64))
    features: Mapped[dict] = mapped_column(JSONB)
    actual_arrival: Mapped[datetime | None] = mapped_column(TS)
    actual_confidence: Mapped[str | None] = mapped_column(String(8))

    __table_args__ = (
        UniqueConstraint(
            "trip_id", "service_date", "stop_sequence", "horizon_min", name="uq_prediction_snapshot_key"
        ),
        Index("ix_prediction_snapshots_route_time", "route_id", "snapshot_at"),
        Index("ix_prediction_snapshots_stop_time", "stop_id", "snapshot_at"),
    )


class ActualArrival(Base):
    """Ground truth, inferred from vehicle positions (the TTC feed does not publish actual arrivals)."""

    __tablename__ = "actual_arrivals"
    trip_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    service_date: Mapped[date] = mapped_column(Date, primary_key=True)
    stop_sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    stop_id: Mapped[str] = mapped_column(String(32))
    route_id: Mapped[str] = mapped_column(String(32))
    direction_id: Mapped[int | None] = mapped_column(SmallInteger)
    vehicle_id: Mapped[str | None] = mapped_column(String(32))
    actual_arrival: Mapped[datetime] = mapped_column(TS)
    scheduled_arrival: Mapped[datetime | None] = mapped_column(TS)
    delay_seconds: Mapped[float | None] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(32))
    confidence: Mapped[str] = mapped_column(String(8))  # high | medium | low
    bracket_gap_seconds: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())

    __table_args__ = (Index("ix_actual_arrivals_route_time", "route_id", "actual_arrival"),)


class TripProcessing(Base):
    """Bookkeeping so the arrival-inference job processes each finished trip instance exactly once."""

    __tablename__ = "trip_processing"
    trip_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    service_date: Mapped[date] = mapped_column(Date, primary_key=True)
    n_positions: Mapped[int] = mapped_column(Integer)
    n_arrivals: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    processed_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class StopHourStat(Base):
    """Rolling historical aggregates used as model features (recomputed hourly)."""

    __tablename__ = "stop_hour_stats"
    route_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    direction_id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    stop_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    day_type: Mapped[str] = mapped_column(String(8), primary_key=True)  # weekday | saturday | sunday
    hour: Mapped[int] = mapped_column(SmallInteger, primary_key=True)  # Toronto local hour
    median_delay_s: Mapped[float | None] = mapped_column(Float)
    median_speed_mps: Mapped[float | None] = mapped_column(Float)
    n: Mapped[int] = mapped_column(Integer)
    computed_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job: Mapped[str] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(TS)
    finished_at: Mapped[datetime] = mapped_column(TS)
    status: Mapped[str] = mapped_column(String(16))  # ok | partial | error
    n_vehicles: Mapped[int | None] = mapped_column(Integer)
    n_new_positions: Mapped[int | None] = mapped_column(Integer)
    n_etas: Mapped[int | None] = mapped_column(Integer)
    n_snapshots: Mapped[int | None] = mapped_column(Integer)
    n_rejected: Mapped[int | None] = mapped_column(Integer)
    detail: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_ingestion_runs_started", "started_at"),)
