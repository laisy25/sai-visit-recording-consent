"""拜访录音告知同意：建 9 张表

Revision ID: 0001_recording_consent
Revises:
Create Date: 2027-02-18
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_recording_consent"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _base():
    """统一字段：id(UUID) / org_id / site_id / created_at / created_by / updated_at / deleted_at."""
    return [
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "sai_statement_version",
        *_base(),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("statement_text", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("effective_at", sa.DateTime(), nullable=False),
        sa.Column("published_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.UniqueConstraint("org_id", "version", name="uq_sai_statement_version_org_version"),
    )
    op.create_index("ix_sai_statement_version_org_id", "sai_statement_version", ["org_id"])
    op.create_index("uq_sai_statement_version_active", "sai_statement_version", ["org_id"],
                    unique=True,
                    postgresql_where=sa.text("is_active AND deleted_at IS NULL"),
                    sqlite_where=sa.text("is_active = 1 AND deleted_at IS NULL"))

    op.create_table(
        "sai_recording_consent",
        *_base(),
        sa.Column("visit_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("consent_method", sa.String(24), nullable=False),
        sa.Column("consent_at", sa.DateTime(), nullable=False),
        sa.Column("confirmed_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("counterpart_role", sa.String(64), nullable=False),
        sa.Column("statement_version", sa.String(32), nullable=False),
        sa.Column("statement_text", sa.Text(), nullable=False),
        sa.Column("evidence_file_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("acknowledged", sa.Boolean(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("revoke_reason", sa.String(500), nullable=True),
        sa.CheckConstraint(
            "consent_method IN ('verbal_recorded', 'written', 'message')",
            name="ck_sai_recording_consent_method"),
    )
    op.create_index("ix_sai_recording_consent_org_id", "sai_recording_consent", ["org_id"])
    op.create_index("ix_sai_recording_consent_visit_id", "sai_recording_consent", ["visit_id"])
    op.create_index("ix_sai_consent_visit", "sai_recording_consent",
                    ["org_id", "visit_id", "created_at"])
    # 一个拜访只能有一条有效同意；撤回/软删后可以再登记
    op.create_index("uq_sai_consent_active_visit", "sai_recording_consent",
                    ["org_id", "visit_id"], unique=True,
                    postgresql_where=sa.text("revoked_at IS NULL AND deleted_at IS NULL"),
                    sqlite_where=sa.text("revoked_at IS NULL AND deleted_at IS NULL"))

    op.create_table(
        "sai_recording",
        *_base(),
        sa.Column("visit_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("storage_key", sa.String(200), nullable=True),
        sa.Column("original_filename", sa.String(200), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=True),
        sa.Column("idempotency_key", sa.String(80), nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("purged_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("org_id", "idempotency_key", name="uq_sai_recording_idempotency"),
    )
    op.create_index("ix_sai_recording_org_id", "sai_recording", ["org_id"])
    op.create_index("ix_sai_recording_visit_id", "sai_recording", ["visit_id"])
    op.create_index("ix_sai_recording_status", "sai_recording", ["status"])
    op.create_index("ix_sai_recording_visit", "sai_recording",
                    ["org_id", "visit_id", "created_at"])

    op.create_table(
        "sai_transcript",
        *_base(),
        sa.Column("recording_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("visit_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("storage_key", sa.String(200), nullable=True),
        sa.Column("segments", _json(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("produced_at", sa.DateTime(), nullable=False),
        sa.Column("purged_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_sai_transcript_org_id", "sai_transcript", ["org_id"])
    op.create_index("ix_sai_transcript_recording_id", "sai_transcript", ["recording_id"])
    op.create_index("ix_sai_transcript_visit_id", "sai_transcript", ["visit_id"])

    op.create_table(
        "sai_recording_task",
        *_base(),
        sa.Column("recording_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("visit_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("consent_method", sa.String(24), nullable=False),
        sa.Column("check_required", sa.Boolean(), nullable=False),
        sa.Column("check_window_seconds", sa.Integer(), nullable=False),
        sa.Column("keyword_hits", _json(), nullable=False),
        sa.Column("failure_reason", sa.String(64), nullable=True),
        sa.Column("checked_at", sa.DateTime(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("resolution", sa.String(32), nullable=True),
    )
    op.create_index("ix_sai_recording_task_org_id", "sai_recording_task", ["org_id"])
    op.create_index("ix_sai_recording_task_recording_id", "sai_recording_task", ["recording_id"])
    op.create_index("ix_sai_recording_task_visit_id", "sai_recording_task", ["visit_id"])
    op.create_index("ix_sai_recording_task_status", "sai_recording_task", ["status"])

    op.create_table(
        "sai_minutes",
        *_base(),
        sa.Column("recording_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("visit_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("review_status", sa.String(16), nullable=False),
        sa.Column("consent_revoked_at", sa.DateTime(), nullable=True),
        sa.Column("removed_from_queue_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_sai_minutes_org_id", "sai_minutes", ["org_id"])
    op.create_index("ix_sai_minutes_visit_id", "sai_minutes", ["visit_id"])
    op.create_index("ix_sai_minutes_status", "sai_minutes", ["status"])
    op.create_index("ix_sai_minutes_review_status", "sai_minutes", ["review_status"])

    op.create_table(
        "sai_storage_object",
        *_base(),
        sa.Column("visit_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("storage_key", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.UniqueConstraint("org_id", "storage_key", name="uq_sai_storage_key"),
    )
    op.create_index("ix_sai_storage_object_org_id", "sai_storage_object", ["org_id"])
    op.create_index("ix_sai_storage_object_visit_id", "sai_storage_object", ["visit_id"])
    op.create_index("ix_sai_storage_visit", "sai_storage_object", ["org_id", "visit_id", "kind"])

    op.create_table(
        "sai_consent_config",
        *_base(),
        sa.Column("window_seconds", sa.Integer(), nullable=False),
        sa.Column("keywords", _json(), nullable=False),
        sa.Column("updated_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.UniqueConstraint("org_id", name="uq_sai_consent_config_org"),
    )
    op.create_index("ix_sai_consent_config_org_id", "sai_consent_config", ["org_id"])

    # append-only：没有 updated_at / deleted_at
    op.create_table(
        "sai_audit_log",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("resource_type", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("actor_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("detail", _json(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.create_index("ix_sai_audit_log_org_id", "sai_audit_log", ["org_id"])
    op.create_index("ix_sai_audit_log_action", "sai_audit_log", ["action"])
    op.create_index("ix_sai_audit_resource", "sai_audit_log",
                    ["org_id", "resource_type", "resource_id"])
    op.create_index("ix_sai_audit_action", "sai_audit_log", ["org_id", "action", "created_at"])


def downgrade() -> None:
    for table in ("sai_audit_log", "sai_consent_config", "sai_storage_object", "sai_minutes",
                  "sai_recording_task", "sai_transcript", "sai_recording",
                  "sai_recording_consent", "sai_statement_version"):
        op.drop_table(table)
