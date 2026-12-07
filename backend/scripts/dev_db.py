"""Run a portable PostgreSQL 16 for local development WITHOUT Docker (uses the `pgserver` package).

    python scripts/dev_db.py          # starts the server, creates database 'ttc', writes .env, stays running

With Docker installed you don't need this: `docker compose up` runs PostgreSQL for you.
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

import pgserver

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / ".pgdata"
ENV = ROOT / ".env"


# PostgreSQL needs these (often empty) folders in its data directory. Copying/syncing tools frequently
# drop empty folders, which makes the server refuse to start ("could not open directory pg_notify").
PG_EMPTY_DIRS = [
    "pg_commit_ts", "pg_dynshmem", "pg_logical/mappings", "pg_logical/snapshots", "pg_multixact/members",
    "pg_multixact/offsets", "pg_notify", "pg_replslot", "pg_serial", "pg_snapshots", "pg_stat", "pg_stat_tmp",
    "pg_subtrans", "pg_tblspc", "pg_twophase", "pg_wal/archive_status", "pg_xact",
]


def main() -> None:
    if (DATA / "PG_VERSION").exists():
        for d in PG_EMPTY_DIRS:
            (DATA / d).mkdir(parents=True, exist_ok=True)
    srv = pgserver.get_server(str(DATA), cleanup_mode="stop")
    srv.psql("SELECT 1;")
    if "ttc" not in srv.psql("SELECT datname FROM pg_database;"):
        srv.psql("CREATE DATABASE ttc;")
    uri = srv.get_uri()  # postgresql://postgres:@host:port/postgres
    url = re.sub(r"^postgresql://", "postgresql+psycopg://", uri).rsplit("/", 1)[0] + "/ttc"
    lines = [l for l in (ENV.read_text().splitlines() if ENV.exists() else []) if not l.startswith("DATABASE_URL=")]
    ENV.write_text("\n".join([f"DATABASE_URL={url}", *lines]) + "\n")
    print(f"PostgreSQL ready: {url}\n(written to {ENV})", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
