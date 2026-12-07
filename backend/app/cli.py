"""Command-line entry points:  python -m app.cli <command>

  migrate          apply database migrations (alembic upgrade head)
  load-gtfs        download + load static GTFS for tracked routes (skips if version already loaded)
  worker           run the always-on ingestion worker (polls feeds + periodic jobs)
  poll-once        run a single ingestion poll (debugging)
  infer-arrivals   infer actual arrivals for finished trips and fill prediction snapshots
  compute-stats    recompute historical stop/hour aggregates
  train            train + evaluate models on collected data; publish the best one
  archive          export old vehicle_positions to gzipped CSV and delete them from the DB
"""
from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
from pathlib import Path

from app.config import get_settings
from app.db import session_factory


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stdout,
    )


def cmd_migrate(_args) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parent.parent / "alembic"))
    command.upgrade(cfg, "head")


def cmd_load_gtfs(args) -> None:
    from app.gtfs.static_loader import download, load_static_gtfs, resolve_static_url

    s = get_settings()
    if args.zip:
        path, url = Path(args.zip), f"file:{args.zip}"
    else:
        url = resolve_static_url(s)
        path = download(url, s.gtfs_cache_dir)
    with session_factory()() as session, session.begin():
        print(json.dumps(load_static_gtfs(session, path, s.route_ids, source_url=url, force=args.force), default=str))


def cmd_worker(_args) -> None:
    from app.ingest.worker import IngestWorker

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    IngestWorker(get_settings(), session_factory()).run_forever(stop)


def cmd_poll_once(_args) -> None:
    from app.ingest.worker import IngestWorker

    w = IngestWorker(get_settings(), session_factory())
    w.startup()
    print(json.dumps(w.poll_once(), default=str))


def cmd_infer_arrivals(_args) -> None:
    from app.ingest.worker import IngestWorker

    w = IngestWorker(get_settings(), session_factory())
    w.startup()
    print(json.dumps(w.run_arrival_inference(), default=str))


def cmd_compute_stats(_args) -> None:
    from app.ml.stats import compute_stop_hour_stats

    s = get_settings()
    with session_factory()() as session, session.begin():
        print(compute_stop_hour_stats(session, s.route_ids, s.stats_lookback_days))


def cmd_train(args) -> None:
    from app.ml.train import InsufficientDataError, train

    try:
        report = train(get_settings(), session_factory(), min_rows=args.min_rows, publish=not args.no_publish)
    except InsufficientDataError as e:
        print(f"Not training: {e}")
        sys.exit(2)
    print(json.dumps(report["summary"], indent=2, default=str))


def cmd_archive(args) -> None:
    from app.archive import archive_positions

    s = get_settings()
    print(json.dumps(archive_positions(session_factory(), args.older_than_days, args.out_dir), default=str))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="app.cli", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate").set_defaults(fn=cmd_migrate)
    g = sub.add_parser("load-gtfs")
    g.add_argument("--force", action="store_true")
    g.add_argument("--zip", help="load from a local zip instead of downloading")
    g.set_defaults(fn=cmd_load_gtfs)
    sub.add_parser("worker").set_defaults(fn=cmd_worker)
    sub.add_parser("poll-once").set_defaults(fn=cmd_poll_once)
    sub.add_parser("infer-arrivals").set_defaults(fn=cmd_infer_arrivals)
    sub.add_parser("compute-stats").set_defaults(fn=cmd_compute_stats)
    t = sub.add_parser("train")
    t.add_argument("--min-rows", type=int, default=2000)
    t.add_argument("--no-publish", action="store_true", help="evaluate only; do not replace current model")
    t.set_defaults(fn=cmd_train)
    a = sub.add_parser("archive")
    a.add_argument("--older-than-days", type=int, default=120)
    a.add_argument("--out-dir", default="data/archive")
    a.set_defaults(fn=cmd_archive)
    args = p.parse_args(argv)
    _setup_logging(get_settings().log_level)
    args.fn(args)


if __name__ == "__main__":
    main()
