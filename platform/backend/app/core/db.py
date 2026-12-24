from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings

_engine = None
_SessionLocal = None


class Base(DeclarativeBase):
    pass


# Every platform session runs in this zone, so naive datetimes compared with TIMESTAMPTZ columns are read in it.
DB_TIMEZONE = "Asia/Kolkata"


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        _engine = create_engine(
            get_settings().database_url,
            pool_size=5, max_overflow=5, pool_pre_ping=True,
            connect_args={"options": f"-c timezone={DB_TIMEZONE}",
                          "application_name": "infrapulse-platform"},
        )
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _engine


_lock_engines: dict[str, object] = {}


def lock_connection(engine):
    """A dedicated DBAPI connection for a background runner's advisory lock.

    Each runner holds its lock connection for as long as it runs, so these must
    not come out of the request pool (pool_size + max_overflow): ten runners
    would hold every pooled connection and starve requests and the runners' own
    sessions. On PostgreSQL this opens an unpooled connection (closing it really
    closes it, which releases the lock); elsewhere (tests) the engine's own."""
    if engine.dialect.name != "postgresql":
        return engine.raw_connection()
    key = engine.url.render_as_string(hide_password=False)
    if key not in _lock_engines:
        _lock_engines[key] = create_engine(engine.url, poolclass=NullPool,
                                           connect_args={"options": f"-c timezone={DB_TIMEZONE}",
                                                         "application_name": "infrapulse-runner-lock"})
    return _lock_engines[key].raw_connection()


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, committed on success."""
    get_engine()
    db = _SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def session_factory() -> Session:
    """A new Session outside a request (background engine)."""
    get_engine()
    return _SessionLocal()
