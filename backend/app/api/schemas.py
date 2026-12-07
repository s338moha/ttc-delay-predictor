from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class RouteOut(BaseModel):
    route_id: str
    short_name: str
    long_name: str
    color: str | None
    text_color: str | None


class StopOut(BaseModel):
    stop_id: str
    stop_code: str | None
    name: str
    lat: float
    lon: float
    direction_id: int
    stop_order: int
    headsign: str | None


class ShapeOut(BaseModel):
    direction_id: int
    shape_id: str
    headsign: str | None
    points: list[tuple[float, float]]


class VehicleOut(BaseModel):
    vehicle_id: str
    trip_id: str | None
    direction_id: int | None
    headsign: str | None
    lat: float
    lon: float
    bearing: float | None
    speed_kmh: float | None
    on_route: bool
    current_status: str | None
    observed_at: datetime
    age_s: float


class EtaOut(BaseModel):
    arrival: datetime
    minutes: float
    lower: datetime | None = None
    upper: datetime | None = None


class ArrivalOut(BaseModel):
    trip_id: str
    vehicle_id: str | None
    headsign: str | None
    direction_id: int | None
    official: EtaOut
    scheduled: EtaOut | None
    baseline: EtaOut | None
    ml: EtaOut | None
    dist_remaining_m: float | None
    stops_away: int | None
    vehicle_age_s: float | None


class StopArrivalsOut(BaseModel):
    stop: StopOut | None
    generated_at: datetime
    model_version: str | None
    arrivals: list[ArrivalOut]


class MethodMetrics(BaseModel):
    n: int
    mae_s: float | None
    rmse_s: float | None
    bias_s: float | None
    within_60s_pct: float | None


class HorizonEval(BaseModel):
    horizon_min: int
    n: int
    methods: dict[str, MethodMetrics]


class EvaluationOut(BaseModel):
    route_id: str
    days: int
    n_labelled: int
    model_versions: list[str]
    all_methods: list[HorizonEval]        # official vs schedule vs baseline, all labelled snapshots
    with_ml: list[HorizonEval]            # same, restricted to rows where a live ML prediction existed
    by_hour: list[dict]


class HealthOut(BaseModel):
    status: str
    database: bool
    last_poll_at: datetime | None
    last_poll_status: str | None
    seconds_since_last_poll: float | None
    model_version: str | None
    feed_version: str | None
