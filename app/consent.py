"""Consent registration and revocation (the compliance core of this work order).

Two invariants drive the whole module:

1. *One active consent per visit.*  Enforced by taking ``SELECT ... FOR UPDATE``
   on the visit's consent rows and, as the hard stop, by the partial unique index
   ``uq_sai_consent_active_visit``.  A double click must not create two truths.
2. *Revocation is destructive and immediate.*  Recording bytes, transcript bytes
   and the transcript text are gone, the minutes leave the review queue, and the
   only thing left is a tombstone row plus audit events - which is what makes the
   revocation provable afterwards.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, errors, minutes, storage
from .config import get_settings
from .db import for_update
from .detection import normalize_keywords
from .iam import Principal
from .models import (ConsentMethod, MinutesStatus, RecordingStatus, ReviewStatus,
                     SaiConsentConfig, SaiMinutes, SaiRecording, SaiRecordingConsent,
                     SaiRecordingTask, SaiStatementVersion, SaiTranscript, TaskStatus,
                     TranscriptStatus, utcnow)
from .schemas import ConsentCreate


@dataclass(frozen=True)
class ConsentPolicy:
    window_seconds: int
    keywords: tuple[str, ...]
    source: str  # "org" = sai_consent_config 覆盖；"env" = 进程环境变量默认


def resolve_policy(session: Session, org_id: uuid.UUID) -> ConsentPolicy:
    row = session.scalar(sa.select(SaiConsentConfig).where(
        SaiConsentConfig.org_id == org_id, SaiConsentConfig.deleted_at.is_(None)))
    if row is not None:
        keywords = normalize_keywords(row.keywords or [])
        if keywords:
            return ConsentPolicy(window_seconds=int(row.window_seconds),
                                 keywords=keywords, source="org")
    settings = get_settings()
    return ConsentPolicy(window_seconds=settings.disclosure_window_seconds,
                         keywords=normalize_keywords(settings.disclosure_keywords),
                         source="env")


def _consent_rows(session: Session, org_id: uuid.UUID, visit_id: uuid.UUID) -> list[SaiRecordingConsent]:
    stmt = (sa.select(SaiRecordingConsent)
            .where(SaiRecordingConsent.org_id == org_id,
                   SaiRecordingConsent.visit_id == visit_id)
            .order_by(SaiRecordingConsent.created_at.desc())
            .limit(20))
    if for_update(session):
        stmt = stmt.with_for_update()
    return list(session.scalars(stmt).all())


def active_consent(session: Session, org_id: uuid.UUID,
                   visit_id: uuid.UUID) -> SaiRecordingConsent | None:
    return session.scalar(sa.select(SaiRecordingConsent).where(
        SaiRecordingConsent.org_id == org_id,
        SaiRecordingConsent.visit_id == visit_id,
        SaiRecordingConsent.revoked_at.is_(None),
        SaiRecordingConsent.deleted_at.is_(None)))


def consent_state(session: Session, org_id: uuid.UUID, visit_id: uuid.UUID) -> str:
    """``active`` / ``revoked`` / ``missing`` - used in the 412 body for triage."""
    row = active_consent(session, org_id, visit_id)
    if row is not None:
        return "active"
    revoked = session.scalar(sa.select(SaiRecordingConsent.id).where(
        SaiRecordingConsent.org_id == org_id,
        SaiRecordingConsent.visit_id == visit_id,
        SaiRecordingConsent.revoked_at.is_not(None)).limit(1))
    return "revoked" if revoked else "missing"


def _statement(session: Session, org_id: uuid.UUID, version: str) -> SaiStatementVersion:
    row = session.scalar(sa.select(SaiStatementVersion).where(
        SaiStatementVersion.org_id == org_id,
        SaiStatementVersion.version == version,
        SaiStatementVersion.deleted_at.is_(None)))
    if row is None:
        raise errors.ApiError(422, errors.STATEMENT_VERSION_UNKNOWN,
                              f"statement version {version!r} is not maintained for this org")
    if not row.is_active:
        raise errors.ApiError(409, errors.STATEMENT_VERSION_INACTIVE,
                              f"statement version {version!r} is no longer active; register against the current version")
    return row


def register(session: Session, principal: Principal, visit_id: uuid.UUID,
             payload: ConsentCreate) -> dict[str, Any]:
    if not payload.acknowledged:
        raise errors.ApiError(
            422, errors.CONSENT_ACK_REQUIRED,
            "the acknowledgement checkbox (已告知对方本次沟通将录音并用于整理纪要，对方已同意) must be ticked")
    if payload.consent_method not in ConsentMethod.ALL:
        raise errors.ApiError(422, "INVALID_CONSENT_METHOD",
                              f"consent_method must be one of {list(ConsentMethod.ALL)}")

    statement = _statement(session, principal.org_id, payload.statement_version)
    rows = _consent_rows(session, principal.org_id, visit_id)
    active = next((r for r in rows if r.revoked_at is None and r.deleted_at is None), None)
    confirmed_by = payload.confirmed_by or principal.actor_id

    if active is not None and _same_declaration(active, payload, confirmed_by):
        return {"consent": active, "created": False, "superseded_consent_id": None,
                "resumed_task_ids": []}

    now = payload.consent_at or utcnow()
    superseded_id: uuid.UUID | None = None
    if active is not None:
        active.deleted_at = now
        active.updated_at = now
        superseded_id = active.id
        session.flush()
        audit.record(session, principal=principal,
                     action=audit.Action.CONSENT_SUPERSEDED, resource_type="sai_recording_consent",
                     resource_id=active.id,
                     detail={"visit_id": str(visit_id), "replaced_by": "new registration",
                             "old_method": active.consent_method,
                             "old_statement_version": active.statement_version},
                     site_id=principal.site_id)

    row = SaiRecordingConsent(
        id=uuid.uuid4(), org_id=principal.org_id, site_id=principal.site_id,
        visit_id=visit_id, consent_method=payload.consent_method,
        consent_at=now, confirmed_by=confirmed_by,
        counterpart_role=payload.counterpart_role,
        statement_version=statement.version, statement_text=statement.statement_text,
        evidence_file_id=payload.evidence_file_id, acknowledged=True,
        created_by=principal.actor_id, created_at=utcnow(), updated_at=utcnow())
    session.add(row)
    try:
        session.flush()
    except IntegrityError as exc:  # 并发登记：唯一索引赢，输的一方收到明确冲突
        session.rollback()
        raise errors.ApiError(409, "CONSENT_CONFLICT",
                              "another registration for this visit won the race; retry") from exc

    audit.record(session, principal=principal,
                 action=audit.Action.CONSENT_REGISTERED, resource_type="sai_recording_consent",
                 resource_id=row.id,
                 detail={"visit_id": str(visit_id),
                         "consent_method": row.consent_method,
                         "counterpart_role": row.counterpart_role,
                         "statement_version": row.statement_version,
                         "evidence_file_id": str(row.evidence_file_id) if row.evidence_file_id else None,
                         "acknowledged": True,
                         "superseded_consent_id": str(superseded_id) if superseded_id else None},
                 site_id=principal.site_id)

    resumed = _resume_suspended_tasks(session, principal, visit_id, row)
    return {"consent": row, "created": True, "superseded_consent_id": superseded_id,
            "resumed_task_ids": resumed}


def _same_declaration(row: SaiRecordingConsent, payload: ConsentCreate,
                      confirmed_by: uuid.UUID) -> bool:
    return (row.consent_method == payload.consent_method
            and row.statement_version == payload.statement_version
            and row.counterpart_role == payload.counterpart_role
            and row.confirmed_by == confirmed_by
            and row.evidence_file_id == payload.evidence_file_id)


def _resume_suspended_tasks(session: Session, principal: Principal, visit_id: uuid.UUID,
                            consent: SaiRecordingConsent) -> list[uuid.UUID]:
    """书面/消息类同意可以作为口头告知缺失的补证：挂起任务就地恢复。

    ``verbal_recorded`` 的补登记不算补证 - 同一段录音里本来没说的话，再勾一次
    也不会出现，任务仍然是 consent_check_failed。
    """
    if consent.consent_method == ConsentMethod.VERBAL_RECORDED:
        return []
    tasks = list(session.scalars(sa.select(SaiRecordingTask).where(
        SaiRecordingTask.org_id == principal.org_id,
        SaiRecordingTask.visit_id == visit_id,
        SaiRecordingTask.status == TaskStatus.CONSENT_CHECK_FAILED)).all())
    resumed: list[uuid.UUID] = []
    for task in tasks:
        recording = session.get(SaiRecording, task.recording_id)
        transcript = session.scalar(sa.select(SaiTranscript).where(
            SaiTranscript.recording_id == task.recording_id,
            SaiTranscript.deleted_at.is_(None)))
        existing = session.scalar(sa.select(SaiMinutes).where(
            SaiMinutes.recording_id == task.recording_id,
            SaiMinutes.deleted_at.is_(None)).limit(1))
        task.status = TaskStatus.MINUTES_READY
        # 任务已恢复为可出纪要：失败原因不能继续挂在一条成功任务上
        task.failure_reason = None
        task.resolved_at = utcnow()
        task.resolution = "supplementary_consent"
        task.updated_at = utcnow()
        if recording is not None:
            recording.status = RecordingStatus.ONLINE
            recording.updated_at = utcnow()
        if existing is None and transcript is not None:
            minutes.build(session, principal=principal, visit_id=visit_id,
                          recording_id=task.recording_id,
                          segments=transcript.segments or [],
                          consent_method=consent.consent_method,
                          transcript_id=transcript.id)
        audit.record(session, principal=principal,
                     action=audit.Action.TASK_RESUMED, resource_type="sai_recording_task",
                     resource_id=task.id,
                     detail={"visit_id": str(visit_id),
                             "resolution": "supplementary_consent",
                             "consent_id": str(consent.id),
                             "consent_method": consent.consent_method},
                     site_id=principal.site_id)
        resumed.append(task.id)
    session.flush()
    return resumed


def revoke(session: Session, principal: Principal, visit_id: uuid.UUID,
           reason: str | None) -> dict[str, Any]:
    rows = _consent_rows(session, principal.org_id, visit_id)
    active = next((r for r in rows if r.revoked_at is None and r.deleted_at is None), None)
    if active is None:
        latest_revoked = next((r for r in rows if r.revoked_at is not None), None)
        if latest_revoked is None:
            raise errors.ApiError(404, errors.CONSENT_NOT_FOUND,
                                  f"no consent record for visit {visit_id}")
        # 幂等：重复撤回不写第二条审计、不再删一次对象
        return {
            "consent_id": latest_revoked.id,
            "revoked_at": latest_revoked.revoked_at,
            "already_revoked": True,
            "deleted_storage_keys": [], "purged_recording_ids": [],
            "purged_transcript_ids": [], "revoked_minutes_ids": [], "task_ids": [],
        }

    now = utcnow()
    active.revoked_at = now
    active.revoked_by = principal.actor_id
    active.revoke_reason = (reason or "对方撤回同意")[:500]
    active.updated_at = now
    session.flush()

    purged = _purge_visit(session, principal, visit_id)
    audit.record(session, principal=principal,
                 action=audit.Action.CONSENT_REVOKED, resource_type="sai_recording_consent",
                 resource_id=active.id,
                 detail={"visit_id": str(visit_id),
                         "consent_method": active.consent_method,
                         "revoke_reason": active.revoke_reason,
                         "revoked_at": now.isoformat(),
                         "deleted_storage_keys": purged["deleted_storage_keys"],
                         "recording_ids": [str(x) for x in purged["purged_recording_ids"]],
                         "transcript_ids": [str(x) for x in purged["purged_transcript_ids"]],
                         "minutes_ids": [str(x) for x in purged["revoked_minutes_ids"]],
                         "task_ids": [str(x) for x in purged["task_ids"]]},
                 site_id=principal.site_id)
    return {
        "consent_id": active.id, "revoked_at": now, "already_revoked": False,
        "deleted_storage_keys": purged["deleted_storage_keys"],
        "purged_recording_ids": purged["purged_recording_ids"],
        "purged_transcript_ids": purged["purged_transcript_ids"],
        "revoked_minutes_ids": purged["revoked_minutes_ids"],
        "task_ids": purged["task_ids"],
    }


def _purge_visit(session: Session, principal: Principal, visit_id: uuid.UUID) -> dict[str, list]:
    """撤回后的破坏性清理：对象存储字节 + 转写文本 + 纪要队列位置。"""
    now = utcnow()
    deleted_keys = storage.purge_visit(session, principal.org_id, visit_id)

    recordings = list(session.scalars(sa.select(SaiRecording).where(
        SaiRecording.org_id == principal.org_id,
        SaiRecording.visit_id == visit_id,
        SaiRecording.status != RecordingStatus.DELETED)).all())
    transcripts = list(session.scalars(sa.select(SaiTranscript).where(
        SaiTranscript.org_id == principal.org_id,
        SaiTranscript.visit_id == visit_id,
        SaiTranscript.status != TranscriptStatus.PURGED)).all())
    tasks = list(session.scalars(sa.select(SaiRecordingTask).where(
        SaiRecordingTask.org_id == principal.org_id,
        SaiRecordingTask.visit_id == visit_id,
        SaiRecordingTask.status.notin_((TaskStatus.CONSENT_REVOKED,
                                        TaskStatus.RECORDING_DELETED)))).all())
    minute_rows = list(session.scalars(sa.select(SaiMinutes).where(
        SaiMinutes.org_id == principal.org_id,
        SaiMinutes.visit_id == visit_id,
        SaiMinutes.deleted_at.is_(None))).all())

    for recording in recordings:
        recording.status = RecordingStatus.DELETED
        recording.storage_key = None
        recording.purged_at = now
        recording.updated_at = now
    for transcript in transcripts:
        transcript.segments = []
        transcript.storage_key = None
        transcript.status = TranscriptStatus.PURGED
        transcript.purged_at = now
        transcript.updated_at = now
    for task in tasks:
        task.status = TaskStatus.CONSENT_REVOKED
        task.resolved_at = now
        task.resolution = "consent_revoked"
        task.updated_at = now
    for minute in minute_rows:
        minute.status = MinutesStatus.CONSENT_REVOKED
        minute.review_status = ReviewStatus.REMOVED
        minute.consent_revoked_at = now
        minute.removed_from_queue_at = now
        minute.updated_at = now
        audit.record(session, principal=principal,
                     action=audit.Action.MINUTES_REVOKED, resource_type="sai_minutes",
                     resource_id=minute.id,
                     detail={"visit_id": str(visit_id), "reason": "consent_revoked"},
                     site_id=principal.site_id)
    session.flush()
    return {
        "deleted_storage_keys": deleted_keys,
        "purged_recording_ids": [r.id for r in recordings],
        "purged_transcript_ids": [t.id for t in transcripts],
        "revoked_minutes_ids": [m.id for m in minute_rows],
        "task_ids": [t.id for t in tasks],
    }
