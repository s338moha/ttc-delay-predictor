"""Parse + validate GTFS-Realtime messages into plain dataclasses.

Validation rules (rejections are counted and logged, never silently dropped):
* vehicle must have an id, a position, and a timestamp
* coordinates must be inside a Greater Toronto bounding box (filters 0,0 and garbage fixes)
* timestamps may not be >2 min in the future or older than `max_age_s`
* speeds above 40 m/s (144 km/h) are treated as missing
* duplicates within a feed are collapsed (latest observation wins)

Note: in TTC's feeds `stop_id` inside realtime messages does NOT correspond to static GTFS stop_ids,
but (trip_id, stop_sequence) does. Downstream code therefore keys on stop_sequence.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from google.transit import gtfs_realtime_pb2 as rt

from app.timeutil import from_epoch

TORONTO_BBOX = (43.40, 44.10, -79.95, -78.90)  # lat_min, lat_max, lon_min, lon_max
MAX_SPEED_MPS = 40.0
_STATUS = {0: "INCOMING_AT", 1: "STOPPED_AT", 2: "IN_TRANSIT_TO"}
_TRIP_CANCELED = rt.TripDescriptor.CANCELED
_STU_SKIPPED = rt.TripUpdate.StopTimeUpdate.SKIPPED
_STU_NO_DATA = rt.TripUpdate.StopTimeUpdate.NO_DATA


@dataclass(frozen=True)
class VehicleObs:
    vehicle_id: str
    trip_id: str | None
    route_id: str
    lat: float
    lon: float
    bearing: float | None
    speed_mps: float | None
    current_stop_sequence: int | None
    current_status: str | None
    observed_at: datetime


@dataclass(frozen=True)
class StopEta:
    trip_id: str
    route_id: str
    vehicle_id: str | None
    stop_sequence: int
    predicted_arrival: datetime
    feed_timestamp: datetime


def _in_bbox(lat: float, lon: float) -> bool:
    lat_min, lat_max, lon_min, lon_max = TORONTO_BBOX
    return lat_min <= lat <= lat_max and lon_min <= lon <= lon_max


def parse_vehicle_positions(
    feed: rt.FeedMessage, route_ids: set[str] | list[str], now: datetime, max_age_s: float = 1800
) -> tuple[list[VehicleObs], Counter]:
    routes = set(route_ids)
    rejected: Counter = Counter()
    latest: dict[str, VehicleObs] = {}
    header_ts = feed.header.timestamp if feed.header.HasField("timestamp") else 0
    for ent in feed.entity:
        if not ent.HasField("vehicle"):
            continue
        v = ent.vehicle
        route_id = v.trip.route_id if v.HasField("trip") else ""
        if route_id not in routes:
            continue
        vid = (v.vehicle.id if v.HasField("vehicle") else "") or ent.id
        if not vid:
            rejected["no_vehicle_id"] += 1
            continue
        if not v.HasField("position"):
            rejected["no_position"] += 1
            continue
        lat, lon = float(v.position.latitude), float(v.position.longitude)
        if not _in_bbox(lat, lon):
            rejected["out_of_bounds"] += 1
            continue
        ts = v.timestamp or header_ts
        if not ts:
            rejected["no_timestamp"] += 1
            continue
        observed = from_epoch(ts)
        if observed > now + timedelta(minutes=2):
            rejected["future_timestamp"] += 1
            continue
        if (now - observed).total_seconds() > max_age_s:
            rejected["stale"] += 1
            continue
        speed = float(v.position.speed) if v.position.HasField("speed") else None
        if speed is not None and not (0 <= speed <= MAX_SPEED_MPS):
            speed = None
        obs = VehicleObs(
            vehicle_id=vid,
            trip_id=(v.trip.trip_id or None),
            route_id=route_id,
            lat=lat,
            lon=lon,
            bearing=float(v.position.bearing) if v.position.HasField("bearing") else None,
            speed_mps=speed,
            current_stop_sequence=int(v.current_stop_sequence) if v.HasField("current_stop_sequence") else None,
            current_status=_STATUS.get(v.current_status) if v.HasField("current_status") else None,
            observed_at=observed,
        )
        prev = latest.get(vid)
        if prev is not None:
            rejected["duplicate_in_feed"] += 1
            if prev.observed_at >= observed:
                continue
        latest[vid] = obs
    return list(latest.values()), rejected


def parse_trip_updates(
    feed: rt.FeedMessage, route_ids: set[str] | list[str], now: datetime
) -> tuple[list[StopEta], Counter]:
    routes = set(route_ids)
    rejected: Counter = Counter()
    out: dict[tuple[str, int], StopEta] = {}
    header_ts = feed.header.timestamp if feed.header.HasField("timestamp") else 0
    lo, hi = now - timedelta(hours=1), now + timedelta(hours=3)
    for ent in feed.entity:
        if not ent.HasField("trip_update"):
            continue
        tu = ent.trip_update
        if tu.trip.route_id not in routes:
            continue
        if not tu.trip.trip_id:
            rejected["no_trip_id"] += 1
            continue
        if tu.trip.schedule_relationship == _TRIP_CANCELED:
            rejected["trip_canceled"] += 1
            continue
        feed_ts = from_epoch(tu.timestamp or header_ts or now.timestamp())
        vid = (tu.vehicle.id or None) if tu.HasField("vehicle") else None
        for stu in tu.stop_time_update:
            if stu.schedule_relationship in (_STU_SKIPPED, _STU_NO_DATA):
                continue
            if not stu.HasField("stop_sequence"):
                rejected["no_stop_sequence"] += 1
                continue
            t = 0
            if stu.HasField("arrival") and stu.arrival.time:
                t = stu.arrival.time
            elif stu.HasField("departure") and stu.departure.time:
                t = stu.departure.time
            if not t:
                rejected["no_time"] += 1
                continue
            predicted = from_epoch(t)
            if not (lo <= predicted <= hi):
                rejected["implausible_time"] += 1
                continue
            key = (tu.trip.trip_id, int(stu.stop_sequence))
            out[key] = StopEta(tu.trip.trip_id, tu.trip.route_id, vid, int(stu.stop_sequence), predicted, feed_ts)
    return list(out.values()), rejected
