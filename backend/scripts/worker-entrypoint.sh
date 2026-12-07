#!/bin/sh
# Container entrypoint for the ingestion worker: migrate, make sure static GTFS is loaded, then run forever.
set -e
python -m app.cli migrate
python -m app.cli load-gtfs || echo "WARNING: static GTFS load failed; the worker will retry on its daily refresh"
exec python -m app.cli worker
