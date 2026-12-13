"""平台统一约定的机械检查（SQLite 上就能跑）：

统一字段、职务不存姓名、金额不存在、审计 append-only。
"""
from __future__ import annotations

from app.models import Base

UNIFIED = {"id", "org_id", "site_id", "created_at", "created_by", "updated_at", "deleted_at"}
BUSINESS_TABLES = (
    "sai_statement_version", "sai_recording_consent", "sai_recording",
    "sai_transcript", "sai_recording_task", "sai_minutes", "sai_storage_object",
    "sai_consent_config",
)


def test_every_business_table_carries_the_unified_columns():
    for name in BUSINESS_TABLES:
        columns = {column.name for column in Base.metadata.tables[name].columns}
        missing = UNIFIED - columns
        assert not missing, f"{name} missing {sorted(missing)}"


def test_audit_table_is_append_only():
    columns = {column.name for column in Base.metadata.tables["sai_audit_log"].columns}
    assert "created_at" in columns
    assert "updated_at" not in columns
    assert "deleted_at" not in columns


def test_no_person_name_column_is_stored_for_the_counterparty():
    names = {column.name for column in Base.metadata.tables["sai_recording_consent"].columns}
    assert "counterpart_role" in names
    for forbidden in ("counterpart_name", "guest_name", "contact_name", "phone", "id_card"):
        assert forbidden not in names


def test_no_money_columns_exist_in_this_work_order():
    for name, table in Base.metadata.tables.items():
        for column in table.columns:
            lowered = column.name.lower()
            for token in ("amount", "price", "fee", "cents", "total_fen"):
                assert token not in lowered, f"{name}.{column.name} looks like money"


def test_all_tables_are_documented():
    assert set(Base.metadata.tables) == set(BUSINESS_TABLES) | {"sai_audit_log"}
    assert len(Base.metadata.tables) == 9
