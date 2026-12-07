from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings


@lru_cache
def get_engine(url: str | None = None) -> Engine:
    return create_engine(url or get_settings().database_url, pool_pre_ping=True, future=True)


def session_factory(url: str | None = None) -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(url), expire_on_commit=False)


TORONTO_POSIX_TZ = "EST5EDT,M3.2.0,M11.1.0"  # same rules as America/Toronto since 2007
_tz_by_url: dict[str, str] = {}


def db_local_tz(session: Session) -> str:
    """Timezone name to use in SQL `AT TIME ZONE`. PostgreSQL builds without the IANA tz database
    (e.g. some portable Windows builds) don't know 'America/Toronto'; fall back to the POSIX rule."""
    engine = session.get_bind().engine
    key = str(engine.url)
    if key not in _tz_by_url:
        with engine.connect() as conn:
            try:
                conn.execute(text("SELECT now() AT TIME ZONE 'America/Toronto'"))
                _tz_by_url[key] = "America/Toronto"
            except DBAPIError:
                _tz_by_url[key] = TORONTO_POSIX_TZ
    return _tz_by_url[key]


def get_session() -> Iterator[Session]:
    """FastAPI dependency."""
    with session_factory()() as session:
        yield session
