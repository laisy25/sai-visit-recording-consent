"""Fixtures: one throw-away SQLite file per test, or a real PostgreSQL 16 when
``SAI_TEST_DATABASE_URL`` points at one (the evidence run uses that).

The app's own ``get_db`` dependency is used as-is - no override - so the commit /
rollback behaviour under test is the production one.  ``configure`` repoints the
process-wide engine at the per-test database.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from app import db as db_module  # noqa: E402
from app.db import build_engine  # noqa: E402
from app.models import Base  # noqa: E402

from support import (ACTOR, ADMIN, ORG_A, ORG_B, SITE_A, SITE_B, auth_headers,  # noqa: E402,F401
                     seed_statement)

TABLES_IN_DELETE_ORDER = (
    "sai_audit_log", "sai_minutes", "sai_recording_task", "sai_transcript",
    "sai_recording", "sai_storage_object", "sai_consent_config",
    "sai_recording_consent", "sai_statement_version",
)


def _is_postgres(url: str) -> bool:
    return url.startswith("postgresql")


@pytest.fixture(autouse=True)
def sane_env(monkeypatch):
    """No stray database file, and never inherit a colleague's keyword list."""
    monkeypatch.setenv("SAI_AUTO_CREATE", "0")
    monkeypatch.delenv("SAI_DISCLOSURE_KEYWORDS", raising=False)
    monkeypatch.delenv("SAI_DISCLOSURE_WINDOW_SECONDS", raising=False)
    monkeypatch.delenv("SAI_OPERATIONAL_ROLES", raising=False)
    monkeypatch.delenv("SAI_ADMIN_ROLES", raising=False)
    yield


@pytest.fixture
def db_url(tmp_path) -> str:
    override = os.getenv("SAI_TEST_DATABASE_URL")
    if override:
        return override
    return f"sqlite+pysqlite:///{(tmp_path / 'sai-consent.db').as_posix()}"


def _truncate(engine) -> None:
    """Empty every business table (``CASCADE`` handles the FK order).

    Called *before* and *after* each case: the suite must be hermetic even when the
    target PostgreSQL database was left dirty by another script (the HTTP smoke uses
    the same database and would otherwise collide with the seeded statement version).
    """
    with engine.begin() as conn:
        for table in TABLES_IN_DELETE_ORDER:
            conn.execute(sa.text(f"TRUNCATE TABLE {table} CASCADE"))


@pytest.fixture
def engine(db_url):
    eng = build_engine(db_url)
    Base.metadata.create_all(eng)
    db_module.configure(db_url)      # 应用自己的 get_db 指向这个库
    if _is_postgres(db_url):
        _truncate(eng)               # 不依赖调用者的“干净库”假设
    yield eng
    db_module.dispose_engine()
    if _is_postgres(db_url):
        _truncate(eng)
    eng.dispose()


@pytest.fixture
def factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@pytest.fixture
def session(factory):
    sess = factory()
    try:
        yield sess
    finally:
        sess.rollback()
        sess.close()


@pytest.fixture
def statements(engine, factory):
    """两个组织各自有一版在用声明。"""
    with factory() as sess:
        seed_statement(sess, org_id=ORG_A, site_id=SITE_A, version="v1")
        seed_statement(sess, org_id=ORG_B, site_id=SITE_B, version="v1")
        sess.commit()
    return {"v1": "v1"}


def _client(*, org=ORG_A, actor=ACTOR, site=SITE_A, roles="sai_sales", headers=None):
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app()
    default_headers = (headers if headers is not None
                       else auth_headers(org=org, actor=actor, site=site, roles=roles))
    with TestClient(app, headers=default_headers) as test_client:
        yield test_client


@pytest.fixture
def client(statements):
    yield from _client()


@pytest.fixture
def admin_client(statements):
    yield from _client(actor=ADMIN, roles="consent_admin")


@pytest.fixture
def other_org_client(statements):
    yield from _client(org=ORG_B, site=SITE_B)


@pytest.fixture
def anon_client(statements):
    """No identity headers at all - the gateway failed to inject them."""
    yield from _client(headers={})
