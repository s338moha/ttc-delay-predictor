"""FastAPI application.  Run:  uvicorn app.api.main:app --reload"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api import schemas
from app.api.services import AppState, collection_stats, evaluation, live_arrivals
from app.config import get_settings
from app.db import get_session, session_factory
from app.models import IngestionRun, Route, RouteStop, ShapePoint, Stop, Trip, Vehicle
from app.timeutil import utcnow

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.s = AppState(settings.route_ids, settings.model_dir)
    try:
        with session_factory()() as session:
            app.state.s.refresh(session)
    except Exception:  # API must start even if DB/static data isn't ready yet
        pass
    yield


app = FastAPI(
    title="TTC Delay Predictor API",
    version="0.1.0",
    description="Live TTC arrival predictions (ML vs official TTC vs schedule) and their measured accuracy.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
    allow_methods=["GET"], allow_headers=["*"],
)


def state(request: Request, session: Session = Depends(get_session)) -> AppState:
    st: AppState = request.app.state.s
    st.refresh(session)
    return st


@app.get("/api/health", response_model=schemas.HealthOut)
def health(request: Request, session: Session = Depends(get_session)):
    try:
        run = session.execute(select(IngestionRun).order_by(IngestionRun.started_at.desc()).limit(1)).scalar_one_or_none()
        db_ok = True
    except Exception:
        run, db_ok = None, False
    age = (utcnow() - run.started_at).total_seconds() if run else None
    st: AppState = request.app.state.s
    st.registry.maybe_reload()
    ok = db_ok and age is not None and age < max(120, settings.poll_interval_seconds * 6)
    return {
        "status": "ok" if ok else "degraded", "database": db_ok,
        "last_poll_at": run.started_at if run else None, "last_poll_status": run.status if run else None,
        "seconds_since_last_poll": age, "model_version": st.registry.version, "feed_version": st.cache.feed_version,
    }


@app.get("/api/routes", response_model=list[schemas.RouteOut])
def routes(session: Session = Depends(get_session)):
    return session.execute(select(Route).where(Route.route_id.in_(settings.route_ids)).order_by(Route.route_id)).scalars().all()


@app.get("/api/routes/{route_id}/stops", response_model=list[schemas.StopOut])
def route_stops(route_id: str, session: Session = Depends(get_session)):
    rows = session.execute(
        select(Stop, RouteStop).join(RouteStop, RouteStop.stop_id == Stop.stop_id)
        .where(RouteStop.route_id == route_id).order_by(RouteStop.direction_id, RouteStop.stop_order)
    ).all()
    if not rows:
        raise HTTPException(404, f"No stops for route {route_id}")
    return [dict(stop_id=s.stop_id, stop_code=s.stop_code, name=s.name, lat=s.lat, lon=s.lon,
                 direction_id=rs.direction_id, stop_order=rs.stop_order, headsign=rs.headsign) for s, rs in rows]


@app.get("/api/routes/{route_id}/shape", response_model=list[schemas.ShapeOut])
def route_shape(route_id: str, session: Session = Depends(get_session)):
    mains = session.execute(
        select(RouteStop.direction_id, RouteStop.shape_id, RouteStop.headsign)
        .where(RouteStop.route_id == route_id).distinct()
    ).all()
    out = []
    for did, sid, headsign in mains:
        pts = session.execute(select(ShapePoint.lat, ShapePoint.lon).where(ShapePoint.shape_id == sid)
                              .order_by(ShapePoint.seq)).all()
        out.append({"direction_id": did, "shape_id": sid, "headsign": headsign, "points": [(a, b) for a, b in pts]})
    return out


@app.get("/api/routes/{route_id}/vehicles", response_model=list[schemas.VehicleOut])
def route_vehicles(route_id: str, session: Session = Depends(get_session)):
    now = utcnow()
    rows = session.execute(
        select(Vehicle, Trip.direction_id, Trip.headsign).outerjoin(Trip, Trip.trip_id == Vehicle.trip_id)
        .where(Vehicle.route_id == route_id, Vehicle.observed_at > text("now() - interval '5 minutes'"))
    ).all()
    return [dict(
        vehicle_id=v.vehicle_id, trip_id=v.trip_id, direction_id=did, headsign=hs, lat=v.lat, lon=v.lon,
        bearing=v.bearing, speed_kmh=round(v.speed_mps * 3.6, 1) if v.speed_mps is not None else None,
        on_route=v.dist_along_m is not None, current_status=v.current_status, observed_at=v.observed_at,
        age_s=(now - v.observed_at).total_seconds(),
    ) for v, did, hs in rows]


@app.get("/api/stops/{stop_id}/arrivals", response_model=schemas.StopArrivalsOut)
def stop_arrivals(stop_id: str, route_id: str | None = None, limit: int = Query(6, ge=1, le=20),
                  session: Session = Depends(get_session), st: AppState = Depends(state)):
    stop = session.get(Stop, stop_id)
    if stop is None:
        raise HTTPException(404, "Unknown stop")
    rs = session.execute(select(RouteStop).where(RouteStop.stop_id == stop_id).limit(1)).scalar_one_or_none()
    result = live_arrivals(session, st, stop_id, route_id, limit)
    result["stop"] = dict(stop_id=stop.stop_id, stop_code=stop.stop_code, name=stop.name, lat=stop.lat, lon=stop.lon,
                          direction_id=rs.direction_id if rs else 0, stop_order=rs.stop_order if rs else 0,
                          headsign=rs.headsign if rs else None)
    return result


@app.get("/api/evaluation", response_model=schemas.EvaluationOut)
def get_evaluation(route_id: str = settings.route_ids[0], days: int = Query(30, ge=1, le=365),
                   session: Session = Depends(get_session)):
    return evaluation(session, route_id, days, settings.eval_horizons)


@app.get("/api/model")
def model_info(request: Request):
    st: AppState = request.app.state.s
    st.registry.maybe_reload()
    report_path = Path(settings.model_dir) / "current_report.json"
    report = json.loads(report_path.read_text()) if report_path.exists() else None
    return {"loaded": st.registry.version is not None, "metadata": st.registry.metadata, "report": report}


@app.get("/api/stats/collection")
def stats_collection(session: Session = Depends(get_session)):
    return collection_stats(session)
