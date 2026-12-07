"""Wait until the database in backend/.env accepts connections (used by start.bat)."""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # make `app` importable when run as a script

from sqlalchemy import create_engine, text

from app.config import Settings


def main(timeout_s: float = 90) -> int:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            url = Settings().database_url  # re-read .env each time: dev_db.py rewrites it with a new port
            engine = create_engine(url, connect_args={"connect_timeout": 3})
            with engine.connect() as c:
                c.execute(text("SELECT 1"))
            engine.dispose()
            print("Database is ready.")
            return 0
        except Exception:
            time.sleep(2)
    print("Database did not start in time. Check the 'TTC database' window for errors.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
