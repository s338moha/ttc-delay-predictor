# TTC Delay Predictor

Predicts when TTC **Route 504 King** streetcars will actually reach a stop, and measures, on real collected
data, whether a machine-learning model does better than the TTC's own live estimates.

It runs as a full system: an always-on ingestion pipeline polls the TTC's GTFS-Realtime feeds every 20 s
into PostgreSQL, works out each vehicle's *actual* arrival time from its GPS track, freezes every method's
prediction at fixed horizons for a fair comparison, and trains and evaluates models with a chronological
split. A FastAPI backend and a React dashboard serve live predictions and accuracy reports.

> **Results policy.** Any accuracy figure this project reports comes from the evaluation pipeline below,
> run on data it collected itself. The dashboard flags results as preliminary until there is enough data,
> and only marks a "beats the TTC" claim as supported when the 95% confidence interval excludes zero
> **and** the held-out test set covers at least 3 service days.

---

## Architecture

```
 TTC BusTime GTFS-RT ──(every 20 s)──►  worker  ──►  PostgreSQL  ◄──  api (FastAPI)  ◄──  web (React)
   /vehicles  /trips                     │  ▲            ▲
 City of Toronto Open Data ─(daily)──────┘  │            │
   "Complete GTFS" static schedule          └── models/current.joblib ◄── `app.cli train`
```

| Service | What it does |
|---|---|
| **worker** (`app/ingest/worker.py`) | Polls feeds with retry + exponential backoff. Validates, de-duplicates and stores positions; projects each GPS fix onto the route shape; upserts live ETAs; freezes prediction snapshots. Periodic jobs: infer actual arrivals (5 min), recompute historical stats (hourly), refresh static GTFS (daily). |
| **api** (`app/api`) | REST endpoints for routes, stops, shapes, live vehicles, per-stop arrival predictions (ML vs TTC vs schedule vs baseline), evaluation metrics, model card and pipeline health. OpenAPI docs at `/docs`. |
| **web** (`frontend/`) | React + TypeScript + Tailwind + Recharts + Leaflet/OpenStreetMap dashboard. |
| **db** | PostgreSQL 16, schema managed by Alembic migrations. |

## Data sources (verified, not assumed)

| Feed | URL | Notes |
|---|---|---|
| Vehicle positions | `https://bustime.ttc.ca/gtfsrt/vehicles` | GTFS-RT protobuf, no key. Buses and streetcars (no subway). |
| Trip updates | `https://bustime.ttc.ca/gtfsrt/trips` | The official TTC arrival predictions. Contains **future stops only**. |
| Static GTFS | City of Toronto CKAN package `merged-gtfs-ttc-routes-and-schedules` | Resolved through the CKAN API at runtime. Updated about every 6 weeks. |

Findings from probing the feeds that shaped the design:

* **Use the *merged* "Complete GTFS" package.** Its `trip_id`s match 99% of realtime trips. The older
  "TTC Routes and Schedules" package matched almost none.
* **Realtime `stop_id`s don't match static `stop_id`s**, but `(trip_id, stop_sequence)` matches exactly, so
  every join uses stop_sequence.
* **There are no published actual arrivals.** Trip updates drop a stop once it's passed, so ground truth
  has to be inferred from GPS (see below).
* **Service variations are common.** Route 504 currently runs a 504C replacement-bus pattern more often
  than the full streetcar pattern, and some vehicles report positions ~375 m off the scheduled shape
  (diversions). Those fixes are kept but get no route distance, so they never produce false arrivals.
* Licence: Open Government Licence – Toronto (attribution required; included in the UI).

## Ground truth: inferring actual arrivals

`app/arrivals.py`. For each finished trip instance (`trip_id` + service date):

1. Each GPS fix was projected onto the GTFS shape at ingest time, giving distance along the route in meters.
2. Distances are made monotone (running max), so GPS jitter backwards can't create false arrivals.
3. **Arrival** is the moment the vehicle first comes within 20 m of the stop's `shape_dist_traveled`,
   linearly interpolated between the two fixes that bracket it.
4. Confidence is graded by the time between those two fixes: ≤45 s **high**, ≤90 s **medium**, ≤180 s
   low, anything longer is discarded. Evaluation uses high and medium only.

Scheduled times are never used as actuals. Limitations: constant speed is assumed between fixes; stops
already passed when tracking started, short-turned segments and diversions produce no actuals; at a
terminal, fixes beyond the end of the shape are clamped, which biases arrival times late by a few seconds.

## Fair evaluation: prediction snapshots

When the official TTC estimate for a (trip, stop) first drops into a horizon window (1, 2, 3, 4, 5, 7, 10,
12, 15 or 20 minutes), the worker records **at that same instant**:

* the official TTC predicted arrival
* the scheduled arrival
* a distance ÷ historical-speed baseline
* the ML prediction and its 10–90% interval (once a model exists)
* the full feature vector the model saw

Every method is scored against the same inferred actual arrival. Because the features are stored at
snapshot time, training uses exactly what was knowable then: no leakage, and no train/serve skew, since
the worker, the API and training all call the same `compute_features`.

## Model

Features (`app/ml/features.py`): distance remaining, stops remaining, official ETA, scheduled remaining
time, current schedule deviation, instantaneous and 5-minute along-route speed, stopped flag, GPS fix age,
time of day (cyclic), day of week, weekend, historical median delay at the target stop and historical
median route speed for that hour and day type, and direction. Weather and traffic are deliberately left
out: there was no free source that is reliable both live and historically.

Training (`app/ml/train.py`):

1. **Chronological split** by trip instance, or by service day once there are 5 or more days:
   70% train, 15% validation, 15% test. Nothing is shuffled, and no trip spans two splits.
2. **Baselines:** schedule, official TTC, and distance ÷ historical speed.
3. **Candidates:** Random Forest, HistGradientBoosting (L1 loss), XGBoost (L1 loss). The winner is chosen
   on **validation** MAE only.
4. The winner is refit on train + validation and scored **once** on test: MAE, RMSE, median and p90
   absolute error, bias, % within 60 s and 120 s, overall and per horizon. A **trip-clustered paired
   bootstrap** gives the 95% CI of the improvement over the TTC (rows within a trip are correlated, so
   resampling rows would give overconfident intervals).
5. Quantile models (p10 and p90) produce prediction intervals, which are published only if test coverage
   is within ±10 points of the nominal 80%.
6. Permutation feature importance is computed on test. The model is published atomically to
   `models/current.joblib`, and the worker and API hot-reload it.

## Database

Alembic migration `backend/alembic/versions/0001_initial_schema.py`. Main tables:

| Table | Purpose / key design points |
|---|---|
| `routes`, `stops`, `trips`, `stop_times`, `shape_points`, `route_stops` | Static GTFS for tracked routes only, replaced per feed version. `stop_times` = scheduled arrivals. |
| `vehicle_positions` | Append-only GPS history. `UNIQUE(vehicle_id, observed_at)` for idempotent ingest, a btree on `(trip_id, service_date, observed_at)`, and a **BRIN** index on `observed_at` (tiny and ideal for time-ordered appends). |
| `vehicles` | Latest state per vehicle (upsert). |
| `official_eta_latest` | Latest TTC estimate per (trip, stop); small, constantly overwritten. |
| `prediction_snapshots` | The "predictions" table: all methods plus features, then actual arrival once known. `UNIQUE(trip, service_date, stop_sequence, horizon)`. |
| `actual_arrivals` | Inferred ground truth with method, confidence and bracket gap. |
| `stop_hour_stats` | Rolling 28-day median delay and speed per stop, hour and day type (SQL window functions + `percentile_cont`). |
| `trip_processing`, `ingestion_runs` | Bookkeeping and per-poll audit log (pruned after 14 days). |

History tables don't foreign-key into `trips`, because trips are retired between feed versions while
their history must be kept. All timestamps are `TIMESTAMPTZ` stored in UTC and converted to
America/Toronto for display, features and GTFS service-day maths (GTFS "noon minus 12 h" semantics,
correct across DST changes).

**Retention:** `python -m app.cli archive --older-than-days 120` exports old raw positions to gzipped daily
CSVs and deletes them from the hot table. Derived tables are kept.

## Running it

### Quick start on Windows (no Docker)

Needs Python 3.12+ and Node.js 20+.

1. Double-click **`setup.bat`** once to install dependencies (a few minutes).
2. Double-click **`start.bat`**. It opens four windows (database, collector, API, website) and then
   http://localhost:5173. Leave those windows open while you want data collected.
3. Double-click **`stop.bat`** to shut everything down cleanly. Collected data is kept.
4. Double-click **`run-tests.bat`** to run the test suite.

### With Docker (recommended for long-running collection)

```bash
cp .env.example .env
docker compose up -d --build        # db + worker + api + web
open http://localhost:8080          # dashboard   (API docs: http://localhost:8000/docs)
```

The worker starts collecting immediately and keeps running whether or not anyone has the site open. A
restart loses nothing: all state is in PostgreSQL, and inserts are idempotent.

After a few days of collection (more is better; weeks for robust claims):

```bash
docker compose run --rm train
```

### Without Docker (local development)

```bash
cd backend
python -m venv .venv && .venv/Scripts/activate      # Windows; use .venv/bin/activate on macOS/Linux
pip install -r requirements-dev.txt
python scripts/dev_db.py        # portable PostgreSQL (keep running); writes DATABASE_URL to backend/.env
python -m app.cli migrate
python -m app.cli load-gtfs
python -m app.cli worker        # collector (keep running)
uvicorn app.api.main:app --reload --port 8000

cd ../frontend && npm install && npm run dev      # http://localhost:5173
```

### CLI

```
python -m app.cli migrate | load-gtfs [--force] | worker | poll-once | infer-arrivals
                 | compute-stats | train [--min-rows N] [--no-publish] | archive [--older-than-days N]
```

### Tests

```bash
cd backend && pytest -q
```

22 tests: unit tests (parsing and validation, retry/backoff, shape projection, DST-correct service-day
maths, arrival interpolation, features, metrics, bootstrap, leakage-free split) and an end-to-end test
that loads a synthetic GTFS feed into a real PostgreSQL, runs the worker against simulated GTFS-RT, checks
de-duplication, compares inferred arrivals with the simulated truth, checks snapshot labelling, and calls
the API. Synthetic data exists only in tests and is never used for any reported result. CI runs everything
on GitHub Actions against PostgreSQL 16.

## Extending to more routes

Set `ROUTES=504,501,510` and restart the worker. Static load, ingestion, inference, stats and training are
all keyed by `route_id`; the frontend's route constant is the only single-route assumption.
