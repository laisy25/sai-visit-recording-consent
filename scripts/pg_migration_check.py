"""Run ``alembic upgrade head`` and prove migration <-> models agreement on PostgreSQL.

    $env:DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:55457/sai_consent_check"
    python scripts/pg_migration_check.py

Steps: reset public schema -> upgrade head -> compare every table's column set with
``Base.metadata`` -> insert one full row per table -> prove the partial unique index
rejects a second active consent -> downgrade base.  Writes ``evidence/pg-migration.txt``.
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from datetime import timedelta
from pathlib import Path

import sqlalchemy as sa

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.models import (Base, SaiAuditLog, SaiConsentConfig, SaiMinutes,  # noqa: E402
                        SaiRecording, SaiRecordingConsent, SaiRecordingTask,
                        SaiStatementVersion, SaiStorageObject, SaiTranscript, utcnow)

URL = os.getenv("DATABASE_URL", "")
LINES: list[str] = []
OK = True


def note(ok: bool, label: str, detail: str = "") -> None:
    global OK
    OK = OK and ok
    LINES.append(f"{'OK  ' if ok else 'FAIL'}  {label}{('  — ' + detail) if detail else ''}")


def alembic(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["DATABASE_URL"] = URL
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def _tables(engine) -> set[str]:
    return set(sa.inspect(engine).get_table_names())


def main() -> int:
    LINES.append("# alembic <-> models check on PostgreSQL 16")
    LINES.append(f"database : {URL.split('@')[-1] if '@' in URL else URL}")
    LINES.append("")
    if not URL.startswith("postgresql"):
        LINES.append("FAIL  DATABASE_URL must point at PostgreSQL")
        _write()
        return 1

    engine = sa.create_engine(URL, future=True)
    with engine.begin() as conn:
        conn.execute(sa.text("DROP SCHEMA public CASCADE"))
        conn.execute(sa.text("CREATE SCHEMA public"))

    result = alembic("upgrade", "head")
    tail = (result.stdout.decode("utf-8", "replace").strip().splitlines() or [""])[-1]
    note(result.returncode == 0, "alembic upgrade head", tail)

    inspector = sa.inspect(engine)
    actual = _tables(engine) - {"alembic_version"}
    expected = set(Base.metadata.tables)
    note(actual == expected, "表集合与模型一致",
         f"missing={sorted(expected - actual)} extra={sorted(actual - expected)}")

    for table_name in sorted(expected):
        actual_cols = {c["name"] for c in inspector.get_columns(table_name)}
        expected_cols = {c.name for c in Base.metadata.tables[table_name].columns}
        note(actual_cols == expected_cols, f"{table_name} 列集合",
             f"missing={sorted(expected_cols - actual_cols)} "
             f"extra={sorted(actual_cols - expected_cols)}")

    with engine.connect() as conn:
        indexes = {row[0] for row in conn.execute(sa.text(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'sai_recording_consent'"))}
    note("uq_sai_consent_active_visit" in indexes, "有效同意唯一索引存在",
         "uq_sai_consent_active_visit")

    org = uuid.uuid4()
    site = uuid.uuid4()
    visit = uuid.uuid4()
    now = utcnow().replace(microsecond=0)
    statement_text = "虚构声明：本次沟通将录音并用于整理拜访纪要，对方已同意。"
    statement = SaiStatementVersion(
        id=uuid.uuid4(), org_id=org, site_id=site, version="v1",
        statement_text=statement_text,
        is_active=True, effective_at=now, published_by=uuid.uuid4(),
        created_at=now, updated_at=now)
    consent = SaiRecordingConsent(
        id=uuid.uuid4(), org_id=org, site_id=site, visit_id=visit,
        consent_method="verbal_recorded", consent_at=now, confirmed_by=uuid.uuid4(),
        counterpart_role="园区行政主管", statement_version="v1",
        statement_text=statement_text, acknowledged=True,
        created_at=now, updated_at=now)
    recording = SaiRecording(
        id=uuid.uuid4(), org_id=org, site_id=site, visit_id=visit,
        storage_key="sai/demo/recording/0001.m4a", original_filename="visit.m4a",
        content_type="audio/m4a", duration_seconds=900, size_bytes=4718592,
        status="consent_check_failed", created_at=now, updated_at=now)
    transcript = SaiTranscript(
        id=uuid.uuid4(), org_id=org, site_id=site, recording_id=recording.id,
        visit_id=visit, storage_key="sai/demo/transcript/0001.json",
        segments=[{"start_ms": 12000, "end_ms": 18000,
                   "text": "本次沟通我会录音，用于整理纪要。"}],
        status="produced", produced_at=now, created_at=now, updated_at=now)
    task = SaiRecordingTask(
        id=uuid.uuid4(), org_id=org, site_id=site, recording_id=recording.id,
        visit_id=visit, status="consent_check_failed", consent_method="verbal_recorded",
        check_required=True, check_window_seconds=120, keyword_hits=[],
        failure_reason="DISCLOSURE_NOT_FOUND", checked_at=now,
        created_at=now, updated_at=now)
    minutes_row = SaiMinutes(
        id=uuid.uuid4(), org_id=org, site_id=site, recording_id=recording.id,
        visit_id=visit, title="拜访纪要 · demo", summary="虚构纪要正文",
        status="pending_review", review_status="queued", created_at=now, updated_at=now)
    storage_object = SaiStorageObject(
        id=uuid.uuid4(), org_id=org, site_id=site, visit_id=visit,
        storage_key="sai/demo/recording/0001.m4a", kind="recording",
        size_bytes=4718592, created_at=now, updated_at=now)
    config = SaiConsentConfig(
        id=uuid.uuid4(), org_id=org, site_id=site, window_seconds=120,
        keywords=["录音", "记录", "同意"], updated_by=uuid.uuid4(),
        created_at=now, updated_at=now)
    audit_row = SaiAuditLog(
        id=uuid.uuid4(), org_id=org, site_id=site,
        action="sai.recording_consent.registered",
        resource_type="sai_recording_consent", resource_id=consent.id,
        actor_id=uuid.uuid4(),
        detail={"visit_id": str(visit), "consent_method": "verbal_recorded"},
        created_at=now, created_by=uuid.uuid4())

    rows = [statement, consent, recording, transcript, task, minutes_row,
            storage_object, config, audit_row]
    try:
        with sa.orm.Session(engine) as session:
            session.add_all(rows)
            session.commit()
            note(True, "九张表各写一整行", f"{len(rows)} rows")
        with sa.orm.Session(engine) as session:
            found = session.scalar(sa.select(SaiRecordingConsent.counterpart_role))
            note(found == "园区行政主管", "回读中文职务字段", found or "missing")
    except Exception as exc:  # noqa: BLE001 - evidence script: report and continue
        note(False, "九张表各写一整行", f"{type(exc).__name__}: {exc}")

    try:
        with sa.orm.Session(engine) as session:
            session.add(SaiRecordingConsent(
                id=uuid.uuid4(), org_id=org, site_id=site, visit_id=visit,
                consent_method="written", consent_at=now + timedelta(minutes=1),
                confirmed_by=uuid.uuid4(), counterpart_role="园区财务负责人",
                statement_version="v1", statement_text=statement_text,
                acknowledged=True, created_at=now, updated_at=now))
            session.commit()
        note(False, "第二条有效同意被库拒绝", "insert 竟然成功了")
    except sa.exc.IntegrityError as exc:
        note(True, "第二条有效同意被库拒绝", type(exc).__name__)

    try:
        with sa.orm.Session(engine) as session:
            session.add(SaiRecordingConsent(
                id=uuid.uuid4(), org_id=org, site_id=site, visit_id=uuid.uuid4(),
                consent_method="handshake", consent_at=now + timedelta(minutes=2),
                confirmed_by=uuid.uuid4(), counterpart_role="园区运营负责人",
                statement_version="v1", statement_text=statement_text,
                acknowledged=True, created_at=now, updated_at=now))
            session.commit()
        note(False, "非法 consent_method 被 CHECK 拒绝", "insert 竟然成功了")
    except sa.exc.IntegrityError as exc:
        note(True, "非法 consent_method 被 CHECK 拒绝", type(exc).__name__)

    result = alembic("downgrade", "base")
    note(result.returncode == 0, "alembic downgrade base")
    note(_tables(engine) - {"alembic_version"} == set(), "downgrade 后无残留表",
         str(sorted(_tables(engine))))
    engine.dispose()
    _write()
    return 0 if OK else 1


def _write() -> None:
    path = ROOT / "evidence" / "pg-migration.txt"
    path.parent.mkdir(exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(LINES) + "\n")
    print("\n".join(LINES))
    print(f"\nwrote {path}")


if __name__ == "__main__":
    raise SystemExit(main())
