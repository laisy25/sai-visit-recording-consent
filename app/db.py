"""Engine / session plumbing shared by SQLite (tests) and PostgreSQL 16 (prod)."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings, get_settings
from .models import Base

_ENGINE: sa.Engine | None = None
_SESSION_FACTORY: sessionmaker | None = None


def build_engine(url: str | None = None, settings: Settings | None = None) -> sa.Engine:
    st = settings or get_settings()
    target = url or st.database_url
    is_sqlite = target.startswith("sqlite")

    engine = sa.create_engine(
        target,
        future=True,
        pool_pre_ping=True,
        connect_args={"timeout": 30, "check_same_thread": False} if is_sqlite else {},
    )

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - driver hook
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    return engine


def get_engine() -> sa.Engine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = build_engine()
    return _ENGINE


def get_session_factory() -> sessionmaker:
    global _SESSION_FACTORY
    if _SESSION_FACTORY is None:
        _SESSION_FACTORY = sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)
    return _SESSION_FACTORY


def configure(url: str) -> None:
    """Point the process at another database (worker / CLI bootstrap)."""
    global _ENGINE, _SESSION_FACTORY
    _ENGINE = build_engine(url)
    _SESSION_FACTORY = sessionmaker(bind=_ENGINE, expire_on_commit=False, future=True)


def create_all(bind: sa.Engine | None = None) -> None:
    Base.metadata.create_all(bind or get_engine())


def dispose_engine() -> None:
    """Drop the process-wide engine (tests repoint it per case; shutdown calls it once)."""
    global _ENGINE, _SESSION_FACTORY
    if _ENGINE is not None:
        _ENGINE.dispose()
    _ENGINE = None
    _SESSION_FACTORY = None


def drop_all(bind: sa.Engine | None = None) -> None:
    Base.metadata.drop_all(bind or get_engine())


def is_postgres(session: Session) -> bool:
    bind = session.get_bind()
    return bool(bind is not None and bind.dialect.name == "postgresql")


def for_update(session: Session):
    """``SELECT ... FOR UPDATE`` on PostgreSQL; SQLite ignores it (single writer).

    Registration, revocation and task resolution all take this lock on the visible
    consent rows of a visit so two concurrent callers cannot both "see no active
    consent" and both insert one.  The partial unique index is the second line of
    defence.
    """
    return {"with_for_update": True} if is_postgres(session) else {}


@contextmanager
def session_scope(factory: sessionmaker | None = None) -> Iterator[Session]:
    factory = factory or get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
