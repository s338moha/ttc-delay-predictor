"""Synthetic test fixtures: a tiny GTFS feed and GTFS-RT messages for a simulated vehicle.

These exist ONLY for automated tests. They are never written to the real database and never used for
any accuracy claim.
"""
from __future__ import annotations

import io
import math
import zipfile
from datetime import date, datetime

import numpy as np
from google.transit import gtfs_realtime_pb2 as rt

from app.geo import EARTH_RADIUS_M

LAT = 43.648
LON0 = -79.400
ROUTE = "504"
SERVICE_DATE = date(2026, 11, 4)  # a Wednesday
TRIP_START_SECS = 8 * 3600
STOP_SPACING_M = 400.0
N_STOPS = 5
SCHED_GAP_S = 60  # scheduled 60 s between stops (vehicle will run slower -> late)
M_PER_DEG_LON = math.cos(math.radians(LAT)) * math.pi * EARTH_RADIUS_M / 180


def lon_at(dist_m: float) -> float:
    return LON0 + dist_m / M_PER_DEG_LON


def _hms(secs: int) -> str:
    return f"{secs // 3600:02d}:{secs % 3600 // 60:02d}:{secs % 60:02d}"


def gtfs_zip_bytes(trip_ids=("T1", "T2"), version="TEST1") -> bytes:
    length = STOP_SPACING_M * (N_STOPS - 1)
    shape_rows = [f"S1,{LAT},{lon_at(d):.7f},{i + 1},{d:.2f}" for i, d in enumerate(np.linspace(0, length, 33))]
    stops = [f"P{i},{1000 + i},Stop {i},{LAT},{lon_at(i * STOP_SPACING_M):.7f}" for i in range(N_STOPS)]
    stop_times, trips = [], []
    for k, tid in enumerate(trip_ids):
        start = TRIP_START_SECS + k * 1800
        trips.append(f"{ROUTE},1,{tid},East - 504 King towards Test,0,B1,S1")
        for i in range(N_STOPS):
            t = _hms(start + i * SCHED_GAP_S)
            stop_times.append(f"{tid},{t},{t},P{i},{i + 1},{i * STOP_SPACING_M:.2f}")
    files = {
        "feed_info.txt": f"feed_publisher_name,feed_publisher_url,feed_lang,feed_start_date,feed_end_date,feed_version\n"
                         f"TTC,https://www.ttc.ca,en,20261101,20261219,{version}\n",
        "routes.txt": "route_id,agency_id,route_short_name,route_long_name,route_desc,route_type,route_url,route_color,route_text_color\n"
                      f"{ROUTE},1,504,King,,0,,ED1C24,FFFFFF\n99,1,99,Other,,3,,000000,FFFFFF\n",
        "trips.txt": "route_id,service_id,trip_id,trip_headsign,direction_id,block_id,shape_id\n" + "\n".join(trips) + "\n",
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence,shape_dist_traveled\n"
                          + "\n".join(stop_times) + "\n",
        "stops.txt": "stop_id,stop_code,stop_name,stop_lat,stop_lon\n" + "\n".join(stops) + "\n",
        "shapes.txt": "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence,shape_dist_traveled\n" + "\n".join(shape_rows) + "\n",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


def vehicle_feed(now: datetime, vehicles: list[dict]) -> rt.FeedMessage:
    """vehicles: dicts with id, trip_id, route_id, lat, lon, [speed, ts, seq]"""
    msg = rt.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    msg.header.timestamp = int(now.timestamp())
    for v in vehicles:
        e = msg.entity.add()
        e.id = v["id"]
        vp = e.vehicle
        vp.trip.trip_id = v["trip_id"]
        vp.trip.route_id = v.get("route_id", ROUTE)
        vp.vehicle.id = v["id"]
        vp.position.latitude = v["lat"]
        vp.position.longitude = v["lon"]
        if v.get("speed") is not None:
            vp.position.speed = v["speed"]
        vp.timestamp = int(v.get("ts", now.timestamp()))
        if v.get("seq") is not None:
            vp.current_stop_sequence = v["seq"]
    return msg


def trip_update_feed(now: datetime, updates: list[dict]) -> rt.FeedMessage:
    """updates: dicts with trip_id, vehicle_id, stops=[(seq, epoch)], [route_id, canceled]"""
    msg = rt.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    msg.header.timestamp = int(now.timestamp())
    for u in updates:
        e = msg.entity.add()
        e.id = u["trip_id"]
        tu = e.trip_update
        tu.trip.trip_id = u["trip_id"]
        tu.trip.route_id = u.get("route_id", ROUTE)
        if u.get("canceled"):
            tu.trip.schedule_relationship = rt.TripDescriptor.CANCELED
        tu.vehicle.id = u.get("vehicle_id", "")
        tu.timestamp = int(now.timestamp())
        for seq, t in u["stops"]:
            s = tu.stop_time_update.add()
            s.stop_sequence = seq
            s.stop_id = f"RT{seq}"  # deliberately NOT the static stop_id, like the real TTC feed
            s.arrival.time = int(t)
    return msg
