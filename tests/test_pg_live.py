"""PostgreSQL 16 only: migration-built schema, partial unique index, JSONB, UTF-8.

Skipped unless ``SAI_TEST_DATABASE_URL`` points at a real PostgreSQL instance
(the evidence run starts one and runs ``alembic upgrade head`` first).
"""
from __future__ import annotations

import os
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (Base, SaiRecordingConsent, SaiStatementVersion, new_uuid,
                        utcnow)

pytestmark = pytest.mark.skipif(
    not os.getenv("SAI_TEST_DATABASE_URL"),
    reason="needs SAI_TEST_DATABASE_URL pointing at PostgreSQL 16")


def _consent(org, site, visit, *, method="verbal_recorded", revoked=False):
    now = utcnow()
    return SaiRecordingConsent(
        id=new_uuid(), org_id=org, site_id=site, visit_id=visit,
        consent_method=method, consent_at=now, confirmed_by=uuid.uuid4(),
        counterpart_role="园区行政主管", statement_version="v1",
        statement_text="虚构声明文本：本次沟通将录音并用于整理纪要，对方已同意。",
        acknowledged=True, revoked_at=now if revoked else None,
        created_at=now, updated_at=now)


def test_dialect_really_is_postgresql(engine):
    assert engine.dialect.name == "postgresql"
    with engine.connect() as conn:
        assert conn.execute(sa.text("SHOW server_version")).scalar().startswith("16.")


def test_migration_created_exactly_the_model_tables(engine):
    inspector = sa.inspect(engine)
    tables = set(inspector.get_table_names())
    assert set(Base.metadata.tables) <= tables
    assert "alembic_version" in tables, "evidence run must `alembic upgrade head` first"
    with engine.connect() as conn:
        revision = conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()
    assert revision == "0001_recording_consent"


def test_partial_unique_index_exists_with_its_predicate(engine):
    with engine.connect() as conn:
        row = conn.execute(sa.text(
            "SELECT indexdef FROM pg_indexes "
            "WHERE tablename = 'sai_recording_consent' "
            "AND indexname = 'uq_sai_consent_active_visit'")).scalar()
    assert row is not None, "the one-active-consent index is missing"
    assert "UNIQUE" in row
    assert "revoked_at IS NULL" in row and "deleted_at IS NULL" in row


def test_json_columns_are_jsonb_on_postgres(engine):
    inspector = sa.inspect(engine)
    expected = {
        "sai_transcript": "segments",
        "sai_recording_task": "keyword_hits",
        "sai_consent_config": "keywords",
        "sai_audit_log": "detail",
    }
    for table, column in expected.items():
        info = next(c for c in inspector.get_columns(table) if c["name"] == column)
        assert "JSONB" in str(info["type"]).upper(), f"{table}.{column} is {info['type']}"


def test_two_active_consents_for_one_visit_are_rejected_by_the_database(engine):
    org, site, visit = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with Session(engine) as session:
        session.add(_consent(org, site, visit))
        session.commit()

    with Session(engine) as session:
        session.add(_consent(org, site, visit, method="written"))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(
            SaiRecordingConsent)) == 1


def test_a_second_consent_is_allowed_after_the_first_is_revoked(engine):
    org, site, visit = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with Session(engine) as session:
        first = _consent(org, site, visit)
        session.add(first)
        session.commit()
        first_id = first.id

    with Session(engine) as session:
        row = session.get(SaiRecordingConsent, first_id)
        row.revoked_at = utcnow()
        session.commit()

    with Session(engine) as session:
        session.add(_consent(org, site, visit, method="written"))
        session.commit()
        assert session.scalar(sa.select(sa.func.count()).select_from(
            SaiRecordingConsent)) == 2


def test_only_one_active_statement_version_per_org(engine):
    org, site = uuid.uuid4(), uuid.uuid4()
    now = utcnow()
    with Session(engine) as session:
        for version in ("v1", "v2"):
            session.add(SaiStatementVersion(
                id=new_uuid(), org_id=org, site_id=site, version=version,
                statement_text="虚构声明文本，用于验证单活版本约束。", is_active=True,
                effective_at=now, created_at=now, updated_at=now))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_chinese_text_survives_a_round_trip(engine):
    org, site, visit = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with Session(engine) as session:
        session.add(_consent(org, site, visit))
        session.commit()
    with Session(engine) as session:
        row = session.scalar(sa.select(SaiRecordingConsent))
        assert row.counterpart_role == "园区行政主管"
        assert "录音" in row.statement_text
        assert row.statement_text.encode("utf-8") == (
            "虚构声明文本：本次沟通将录音并用于整理纪要，对方已同意。").encode("utf-8")
