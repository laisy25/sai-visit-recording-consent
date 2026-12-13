"""SQLAlchemy 2 models for 拜访录音的告知同意登记与上传前强制校验.

Platform conventions applied here:
  * every business table carries id(UUID), org_id, site_id, created_at,
    created_by, updated_at, deleted_at (soft delete);
  * no money columns in this work order, so the integer-cents rule does not apply;
  * timestamps are naive UTC (``utcnow``) so PostgreSQL 16 and the SQLite test
    harness compare identically;
  * JSON is `JSONB` on PostgreSQL and `JSON` on SQLite (``with_variant``);
  * the ``consent_method`` enum is stored as VARCHAR + CHECK (see
    ``ck_sai_recording_consent_method``), not as a native PG enum type: adding a
    consent method later must not need ``ALTER TYPE`` on a live table.

Audit log exception: ``sai_audit_log`` is append-only (it is the platform's
S2-AUDIT write contract), so it has no ``updated_at`` / ``deleted_at``.  A row
that can be edited is not an audit row.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """Naive UTC now - the single clock source of this module."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_uuid() -> uuid.UUID:
    return uuid.uuid4()


def json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


class Base(DeclarativeBase):
    pass


class ConsentMethod:
    """告知方式：录音开头口头告知 / 书面同意 / 消息确认。"""

    VERBAL_RECORDED = "verbal_recorded"
    WRITTEN = "written"
    MESSAGE = "message"

    ALL: tuple[str, ...] = (VERBAL_RECORDED, WRITTEN, MESSAGE)


class TaskStatus:
    CONSENT_CHECK_FAILED = "consent_check_failed"   # 挂起：等补书面证据或删录音
    MINUTES_READY = "minutes_ready"                 # 通过：纪要已生成并进复核队列
    RECORDING_DELETED = "recording_deleted"         # 挂起后选择删除录音
    CONSENT_REVOKED = "consent_revoked"             # 撤回：录音/转写已删，纪要撤下


class RecordingStatus:
    ONLINE = "online"
    CONSENT_CHECK_FAILED = "consent_check_failed"
    DELETED = "deleted"


class TranscriptStatus:
    PRODUCED = "produced"
    PURGED = "purged"


class MinutesStatus:
    PENDING_REVIEW = "pending_review"
    CONSENT_REVOKED = "consent_revoked"


class ReviewStatus:
    QUEUED = "queued"
    REMOVED = "removed"


class StorageKind:
    RECORDING = "recording"
    TRANSCRIPT = "transcript"
    EVIDENCE = "evidence"


class _AuditMixin:
    """The six platform columns every business table must carry."""

    org_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(), nullable=False, default=utcnow)
    created_by: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(), nullable=False, default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime())


class SaiStatementVersion(_AuditMixin, Base):
    """同意声明文本的一个版本，由管理员维护；同一组织同时只有一个在用版本。

    ``version`` 是业务版本号（如 ``v3``），同意记录只存版本号 + 当时的文本快照，
    这样管理员改文案不会改写历史同意的具体含义。
    """

    __tablename__ = "sai_statement_version"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    version: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    statement_text: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    is_active: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, default=False)
    effective_at: Mapped[datetime] = mapped_column(sa.DateTime(), nullable=False, default=utcnow)
    published_by: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))

    __table_args__ = (
        sa.UniqueConstraint("org_id", "version", name="uq_sai_statement_version_org_version"),
        # 同一组织只能有一个在用版本：部分唯一索引，改版时先停用再启用
        sa.Index("uq_sai_statement_version_active", "org_id", unique=True,
                 postgresql_where=sa.text("is_active AND deleted_at IS NULL"),
                 sqlite_where=sa.text("is_active = 1 AND deleted_at IS NULL")),
    )


class SaiRecordingConsent(_AuditMixin, Base):
    """一条「已告知对方并取得同意」的登记。撤回后行保留（撤销也是事实）。"""

    __tablename__ = "sai_recording_consent"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    visit_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    consent_method: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    consent_at: Mapped[datetime] = mapped_column(sa.DateTime(), nullable=False, default=utcnow)
    # 我方确认人（业务员），不是对方；对方只留职务，不留姓名
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))
    counterpart_role: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    statement_version: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    # 声明文本快照：管理员事后改文案，历史记录仍是当时的那段话
    statement_text: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    evidence_file_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))
    acknowledged: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, default=True)
    revoked_at: Mapped[datetime | None] = mapped_column(sa.DateTime())
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))
    revoke_reason: Mapped[str | None] = mapped_column(sa.String(500))

    __table_args__ = (
        # consent_method 是需求里的枚举：API 先卡 Literal，数据库再兜一层 CHECK，
        # 这样绕过接口直接写库也写不进 verbal_recorded/written/message 之外的值
        sa.CheckConstraint(
            "consent_method IN ('verbal_recorded', 'written', 'message')",
            name="ck_sai_recording_consent_method"),
        # 一个拜访同时只能有一条有效同意：并发登记由数据库兜底，而不是只靠先查后写
        sa.Index("uq_sai_consent_active_visit", "org_id", "visit_id", unique=True,
                 postgresql_where=sa.text("revoked_at IS NULL AND deleted_at IS NULL"),
                 sqlite_where=sa.text("revoked_at IS NULL AND deleted_at IS NULL")),
        sa.Index("ix_sai_consent_visit", "org_id", "visit_id", "created_at"),
    )


class SaiRecording(_AuditMixin, Base):
    """上传的录音。撤回同意后只留一条脱敏墓碑行，对象存储里的字节被删掉。"""

    __tablename__ = "sai_recording"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    visit_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    storage_key: Mapped[str | None] = mapped_column(sa.String(200))
    original_filename: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    content_type: Mapped[str | None] = mapped_column(sa.String(100))
    duration_seconds: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)
    size_bytes: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)
    checksum: Mapped[str | None] = mapped_column(sa.String(64))
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(80))
    status: Mapped[str] = mapped_column(
        sa.String(24), nullable=False, default=RecordingStatus.ONLINE, index=True)
    purged_at: Mapped[datetime | None] = mapped_column(sa.DateTime())

    __table_args__ = (
        sa.UniqueConstraint("org_id", "idempotency_key", name="uq_sai_recording_idempotency"),
        sa.Index("ix_sai_recording_visit", "org_id", "visit_id", "created_at"),
    )


class SaiTranscript(_AuditMixin, Base):
    """转写稿。撤回后 ``segments`` 清空、对象存储里的稿子删掉。"""

    __tablename__ = "sai_transcript"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    recording_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    visit_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    storage_key: Mapped[str | None] = mapped_column(sa.String(200))
    segments: Mapped[list] = mapped_column(json_type(), nullable=False, default=list)
    status: Mapped[str] = mapped_column(
        sa.String(24), nullable=False, default=TranscriptStatus.PRODUCED)
    produced_at: Mapped[datetime] = mapped_column(sa.DateTime(), nullable=False, default=utcnow)
    purged_at: Mapped[datetime | None] = mapped_column(sa.DateTime())


class SaiRecordingTask(_AuditMixin, Base):
    """语音转写 + 告知检查的任务。状态就是验收要看的那几个词。"""

    __tablename__ = "sai_recording_task"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    recording_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    visit_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    status: Mapped[str] = mapped_column(sa.String(24), nullable=False, index=True)
    consent_method: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    check_required: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, default=False)
    check_window_seconds: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=120)
    keyword_hits: Mapped[list] = mapped_column(json_type(), nullable=False, default=list)
    failure_reason: Mapped[str | None] = mapped_column(sa.String(64))
    checked_at: Mapped[datetime | None] = mapped_column(sa.DateTime())
    resolved_at: Mapped[datetime | None] = mapped_column(sa.DateTime())
    resolution: Mapped[str | None] = mapped_column(sa.String(32))


class SaiMinutes(_AuditMixin, Base):
    """纪要。撤回同意后标 ``consent_revoked`` 并移出复核队列。"""

    __tablename__ = "sai_minutes"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    recording_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))
    visit_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    title: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    summary: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(24), nullable=False, default=MinutesStatus.PENDING_REVIEW, index=True)
    review_status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=ReviewStatus.QUEUED, index=True)
    consent_revoked_at: Mapped[datetime | None] = mapped_column(sa.DateTime())
    removed_from_queue_at: Mapped[datetime | None] = mapped_column(sa.DateTime())


class SaiStorageObject(_AuditMixin, Base):
    """S2-FILE 桩的对象元数据。生产替换成对象存储；这里留着是为了让

    「撤回后存储里查不到」这条验收可以在测试里直接断言，而不是靠日志推断。
    """

    __tablename__ = "sai_storage_object"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    visit_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    storage_key: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    kind: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    size_bytes: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)

    __table_args__ = (
        sa.UniqueConstraint("org_id", "storage_key", name="uq_sai_storage_key"),
        sa.Index("ix_sai_storage_visit", "org_id", "visit_id", "kind"),
    )


class SaiConsentConfig(_AuditMixin, Base):
    """组织级告知检查参数覆盖：窗口秒数与词表。没这行就用环境变量默认值。"""

    __tablename__ = "sai_consent_config"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    window_seconds: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=120)
    keywords: Mapped[list] = mapped_column(json_type(), nullable=False, default=list)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))

    __table_args__ = (
        sa.UniqueConstraint("org_id", name="uq_sai_consent_config_org"),
    )


class SaiAuditLog(Base):
    """S2-AUDIT 写入桩：append-only，没有 updated_at / deleted_at。"""

    __tablename__ = "sai_audit_log"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))
    action: Mapped[str] = mapped_column(sa.String(64), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    resource_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))
    detail: Mapped[dict] = mapped_column(json_type(), nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(), nullable=False, default=utcnow)
    created_by: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True))

    __table_args__ = (
        sa.Index("ix_sai_audit_resource", "org_id", "resource_type", "resource_id"),
        sa.Index("ix_sai_audit_action", "org_id", "action", "created_at"),
    )
