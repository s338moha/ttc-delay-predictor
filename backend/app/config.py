"""Application configuration, loaded from environment variables (and an optional .env file)."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://ttc:ttc@localhost:5432/ttc"

    # Comma-separated GTFS route_ids to track. The architecture supports many; we start with 504 King.
    routes: str = "504"

    # --- Realtime (GTFS-RT, served by TTC BusTime; no API key required) ---
    vehicles_feed_url: str = "https://bustime.ttc.ca/gtfsrt/vehicles"
    trip_updates_feed_url: str = "https://bustime.ttc.ca/gtfsrt/trips"
    poll_interval_seconds: float = 20.0
    http_timeout_seconds: float = 15.0
    http_max_retries: int = 3

    # --- Static GTFS (City of Toronto Open Data, CKAN) ---
    # The *merged* "Complete GTFS" package is the one whose trip_ids match the realtime feed.
    ckan_base_url: str = "https://ckan0.cf.opendata.inter.prod-toronto.ca"
    gtfs_ckan_package: str = "merged-gtfs-ttc-routes-and-schedules"
    gtfs_static_url: str | None = None  # optional override (direct zip URL)
    gtfs_cache_dir: str = "data/gtfs"
    gtfs_refresh_hours: float = 24.0

    # --- Prediction snapshots ---
    # Minutes-before-arrival (per the official TTC estimate) at which all methods' predictions are frozen.
    snapshot_horizons_min: str = "1,2,3,4,5,7,10,12,15,20"
    # Horizons highlighted in evaluation reports.
    eval_horizons_min: str = "2,5,10,15"
    max_vehicle_obs_age_seconds: float = 120.0

    # --- Background jobs ---
    arrival_inference_interval_seconds: float = 300.0
    trip_quiet_minutes: float = 10.0  # a trip is "finished" after this long without observations
    stats_interval_seconds: float = 3600.0
    stats_lookback_days: int = 28
    ingestion_log_retention_days: int = 14

    model_dir: str = "models"
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:5173,http://localhost:8080"

    @property
    def route_ids(self) -> list[str]:
        return [r.strip() for r in self.routes.split(",") if r.strip()]

    @property
    def snapshot_horizons(self) -> list[int]:
        return sorted({int(x) for x in self.snapshot_horizons_min.split(",") if x.strip()})

    @property
    def eval_horizons(self) -> list[int]:
        return sorted({int(x) for x in self.eval_horizons_min.split(",") if x.strip()})


@lru_cache
def get_settings() -> Settings:
    return Settings()
