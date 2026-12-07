"""Test configuration.

DB-backed tests run against TEST_DATABASE_URL if set (CI / Docker), otherwise against a throwaway
PostgreSQL started with the optional `pgserver` package, otherwise they are skipped.
They always use a dedicated, freshly migrated database — never the development database.
"""
from __future__ import annotations

import os
import shutil
import tempfile

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker


def _pgserver_url():
    try:
        import pgserver
    except ImportError:
        return None, None
    d = tempfile.mkdtemp(prefix="ttc-test-pg-")
    srv = pgserver.get_server(d, cleanup_mode="stop")
    return srv.get_uri().replace("postgresql://", "postgresql+psycopg://"), (srv, d)


@pytest.fixture(scope="session")
def db_url():
    url = os.environ.get("TEST_DATABASE_URL")
    handle = None
    if not url:
        url, handle = _pgserver_url()
        if not url:
            pytest.skip("No TEST_DATABASE_URL and pgserver not installed")
    base, _, _ = url.rpartition("/")
    admin = create_engine(f"{base}/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS ttc_test WITH (FORCE)"))
        c.execute(text("CREATE DATABASE ttc_test"))
    admin.dispose()
    test_url = f"{base}/ttc_test"

    from alembic import command
    from alembic.config import Config

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config(os.path.join(here, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(here, "alembic"))
    cfg.attributes["configure_logger"] = False
    os.environ["DATABASE_URL"] = test_url
    from app.config import get_settings

    get_settings.cache_clear()
    command.upgrade(cfg, "head")
    yield test_url
    if handle:
        srv, d = handle
        try:
            srv.cleanup()
        except Exception:
            pass
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(scope="session")
def Session(db_url):
    engine = create_engine(db_url)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()
