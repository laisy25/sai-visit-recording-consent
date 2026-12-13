"""HTTP surface of the consent gate.

Route naming follows the work order: ``POST/DELETE
/api/sai/visits/{visit_id}/recording-consent``; every other route is scoped under
``/api/sai`` and every query is filtered by the caller's ``org_id``.
"""
from __future__ import annotations

import uuid
from typing import Iterator

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from . import audit, consent as consent_module, errors, iam, minutes as minutes_module
from . import recording_flow, storage
from .db import get_session_factory
from .iam import (Principal, get_principal, require_admin, require_operational,
                  require_reader)
from .models import (SaiConsentConfig, SaiMinutes, SaiRecording, SaiRecordingConsent,
                     SaiRecordingTask, SaiStatementVersion, SaiTranscript, utcnow)
from .schemas import (ConsentConfigRead, ConsentConfigUpdate, ConsentCreate,
                      RecordingUpload, StatementCreate)

router = APIRouter(prefix="/api/sai", tags=["sai-consent"])


def get_db() -> Iterator[Session]:
    """One session per request; write endpoints commit *before* returning.

    Deliberately no commit in the teardown: FastAPI runs dependency exit code after
    the response has been sent, so committing there would let a client see ``201``
    and immediately read a state where the write is not visible yet.  The compliance
    chain (consent -> upload -> supplement -> revoke) must be ordered at the wire.
    """
    session = get_session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def consent_as_dict(row: SaiRecordingConsent) -> dict:
    return {
        "id": str(row.id), "visit_id": str(row.visit_id),
        "consent_method": row.consent_method,
        "consent_at": row.consent_at.isoformat() if row.consent_at else None,
        "confirmed_by": str(row.confirmed_by) if row.confirmed_by else None,
        "counterpart_role": row.counterpart_role,
        "statement_version": row.statement_version,
        "statement_text": row.statement_text,
        "evidence_file_id": str(row.evidence_file_id) if row.evidence_file_id else None,
        "acknowledged": row.acknowledged,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "revoke_reason": row.revoke_reason,
        "created_by": str(row.created_by) if row.created_by else None,
    }


# --------------------------------------------------------------------------
# ① 同意登记 / 撤回
# --------------------------------------------------------------------------
@router.post("/visits/{visit_id}/recording-consent", status_code=201)
def register_recording_consent(
    visit_id: uuid.UUID, payload: ConsentCreate, response: Response,
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_operational(principal)
    outcome = consent_module.register(session, principal, visit_id, payload)
    session.commit()
    response.status_code = 201 if outcome["created"] else 200
    return {
        "consent": consent_as_dict(outcome["consent"]),
        "created": outcome["created"],
        "superseded_consent_id": (str(outcome["superseded_consent_id"])
                                  if outcome["superseded_consent_id"] else None),
        "resumed_task_ids": [str(x) for x in outcome["resumed_task_ids"]],
    }


@router.get("/visits/{visit_id}/recording-consent")
def get_recording_consent(
    visit_id: uuid.UUID,
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_reader(principal)
    row = consent_module.active_consent(session, principal.org_id, visit_id)
    if row is None:
        raise errors.ApiError(404, errors.CONSENT_NOT_FOUND,
                              f"no active consent for visit {visit_id}",
                              consent_state=consent_module.consent_state(
                                  session, principal.org_id, visit_id))
    return {"consent": consent_as_dict(row)}


@router.delete("/visits/{visit_id}/recording-consent")
def revoke_recording_consent(
    visit_id: uuid.UUID,
    reason: str | None = Query(default=None, max_length=500),
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_operational(principal)
    outcome = consent_module.revoke(session, principal, visit_id, reason)
    session.commit()
    return {
        "consent_id": str(outcome["consent_id"]),
        "revoked_at": outcome["revoked_at"].isoformat() if outcome["revoked_at"] else None,
        "already_revoked": outcome["already_revoked"],
        "deleted_storage_keys": outcome["deleted_storage_keys"],
        "purged_recording_ids": [str(x) for x in outcome["purged_recording_ids"]],
        "purged_transcript_ids": [str(x) for x in outcome["purged_transcript_ids"]],
        "revoked_minutes_ids": [str(x) for x in outcome["revoked_minutes_ids"]],
        "task_ids": [str(x) for x in outcome["task_ids"]],
        "review_queue_size": len(minutes_module.review_queue(session, principal.org_id)),
    }


# --------------------------------------------------------------------------
# ② 录音上传（闸门）/ 任务 / 纪要
# --------------------------------------------------------------------------
@router.post("/visits/{visit_id}/recordings", status_code=201)
def upload_recording(
    visit_id: uuid.UUID, payload: RecordingUpload, response: Response,
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_operational(principal)
    outcome = recording_flow.upload(session, principal, visit_id, payload)
    session.commit()
    response.status_code = 201 if outcome["created"] else 200
    task = outcome["task"]
    return {
        "recording": recording_flow.recording_as_dict(outcome["recording"]),
        "task": recording_flow.task_as_dict(task) if task is not None else None,
        "minutes_id": str(outcome["minutes_id"]) if outcome["minutes_id"] else None,
        "created": outcome["created"],
    }


@router.get("/visits/{visit_id}/recordings")
def list_recordings(
    visit_id: uuid.UUID,
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_reader(principal)
    rows = list(session.scalars(sa.select(SaiRecording).where(
        SaiRecording.org_id == principal.org_id,
        SaiRecording.visit_id == visit_id).order_by(SaiRecording.created_at)).all())
    return {"items": [recording_flow.recording_as_dict(r) for r in rows]}


@router.delete("/visits/{visit_id}/recordings/{recording_id}")
def delete_recording(
    visit_id: uuid.UUID, recording_id: uuid.UUID,
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_operational(principal)
    recording = session.get(SaiRecording, recording_id)
    if recording is None or recording.org_id != principal.org_id or recording.visit_id != visit_id:
        raise errors.ApiError(404, errors.NOT_FOUND, f"recording {recording_id} not found")
    outcome = recording_flow.delete_recording(session, principal, recording_id)
    session.commit()
    return outcome


@router.get("/visits/{visit_id}/recording-tasks")
def list_tasks(
    visit_id: uuid.UUID,
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_reader(principal)
    rows = list(session.scalars(sa.select(SaiRecordingTask).where(
        SaiRecordingTask.org_id == principal.org_id,
        SaiRecordingTask.visit_id == visit_id).order_by(SaiRecordingTask.created_at)).all())
    return {"items": [recording_flow.task_as_dict(t) for t in rows]}


@router.get("/recording-tasks/{task_id}")
def get_task(
    task_id: uuid.UUID,
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_reader(principal)
    task = session.get(SaiRecordingTask, task_id)
    if task is None or task.org_id != principal.org_id:
        raise errors.ApiError(404, errors.NOT_FOUND, f"task {task_id} not found")
    return {"task": recording_flow.task_as_dict(task)}


@router.get("/visits/{visit_id}/minutes")
def list_minutes(
    visit_id: uuid.UUID,
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_reader(principal)
    rows = minutes_module.find_for_visit(session, principal.org_id, visit_id)
    return {"items": [minutes_module.as_dict(m) for m in rows]}


@router.get("/review-queue")
def review_queue(
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_reader(principal)
    rows = minutes_module.review_queue(session, principal.org_id)
    return {"total": len(rows), "items": [minutes_module.as_dict(m) for m in rows]}


# --------------------------------------------------------------------------
# ③ 同意声明版本（管理员维护）与告知检查参数
# --------------------------------------------------------------------------
@router.post("/statement-versions", status_code=201)
def create_statement_version(
    payload: StatementCreate,
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_admin(principal)
    existing = session.scalar(sa.select(SaiStatementVersion).where(
        SaiStatementVersion.org_id == principal.org_id,
        SaiStatementVersion.version == payload.version,
        SaiStatementVersion.deleted_at.is_(None)))
    if existing is not None:
        raise errors.ApiError(409, errors.INVALID_STATE,
                              f"statement version {payload.version!r} already exists",
                              statement_id=str(existing.id))
    if payload.activate:
        for row in session.scalars(sa.select(SaiStatementVersion).where(
                SaiStatementVersion.org_id == principal.org_id,
                SaiStatementVersion.is_active.is_(True),
                SaiStatementVersion.deleted_at.is_(None))).all():
            row.is_active = False
            row.updated_at = utcnow()
        session.flush()
    row = SaiStatementVersion(
        id=uuid.uuid4(), org_id=principal.org_id, site_id=principal.site_id,
        version=payload.version.strip(), statement_text=payload.statement_text,
        is_active=payload.activate, effective_at=utcnow(),
        published_by=principal.actor_id,
        created_by=principal.actor_id, created_at=utcnow(), updated_at=utcnow())
    session.add(row)
    session.flush()
    audit.record(session, principal=principal,
                 action=audit.Action.STATEMENT_VERSION_PUBLISHED,
                 resource_type="sai_statement_version", resource_id=row.id,
                 detail={"version": row.version, "is_active": row.is_active},
                 site_id=principal.site_id)
    session.commit()
    return {"statement": statement_as_dict(row)}


def statement_as_dict(row: SaiStatementVersion) -> dict:
    return {"id": str(row.id), "version": row.version,
            "statement_text": row.statement_text, "is_active": row.is_active,
            "effective_at": row.effective_at.isoformat() if row.effective_at else None}


@router.get("/statement-versions")
def list_statement_versions(
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_reader(principal)
    rows = list(session.scalars(sa.select(SaiStatementVersion).where(
        SaiStatementVersion.org_id == principal.org_id,
        SaiStatementVersion.deleted_at.is_(None)).order_by(SaiStatementVersion.created_at)).all())
    return {"items": [statement_as_dict(r) for r in rows]}


@router.get("/statement-versions/active")
def active_statement(
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_reader(principal)
    row = session.scalar(sa.select(SaiStatementVersion).where(
        SaiStatementVersion.org_id == principal.org_id,
        SaiStatementVersion.is_active.is_(True),
        SaiStatementVersion.deleted_at.is_(None)))
    if row is None:
        raise errors.ApiError(404, errors.NOT_FOUND, "no active statement version")
    return {"statement": statement_as_dict(row)}


@router.get("/consent-config")
def get_consent_config(
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_reader(principal)
    policy = consent_module.resolve_policy(session, principal.org_id)
    return {"window_seconds": policy.window_seconds,
            "keywords": list(policy.keywords), "source": policy.source}


@router.put("/consent-config")
def put_consent_config(
    payload: ConsentConfigUpdate,
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_admin(principal)
    row = session.scalar(sa.select(SaiConsentConfig).where(
        SaiConsentConfig.org_id == principal.org_id,
        SaiConsentConfig.deleted_at.is_(None)))
    if row is None:
        row = SaiConsentConfig(
            id=uuid.uuid4(), org_id=principal.org_id, site_id=principal.site_id,
            window_seconds=payload.window_seconds, keywords=list(payload.keywords),
            updated_by=principal.actor_id,
            created_by=principal.actor_id, created_at=utcnow(), updated_at=utcnow())
        session.add(row)
    else:
        row.window_seconds = payload.window_seconds
        row.keywords = list(payload.keywords)
        row.updated_by = principal.actor_id
        row.updated_at = utcnow()
    session.flush()
    audit.record(session, principal=principal,
                 action=audit.Action.CONSENT_CONFIG_UPDATED, resource_type="sai_consent_config",
                 resource_id=row.id,
                 detail={"window_seconds": row.window_seconds,
                         "keywords": row.keywords},
                 site_id=principal.site_id)
    session.commit()
    return {"window_seconds": row.window_seconds, "keywords": row.keywords, "source": "org"}


# --------------------------------------------------------------------------
# ④ 审计与存储桩自证（验收④、③要看的东西）
# --------------------------------------------------------------------------
@router.get("/audit-events")
def list_audit_events(
    resource_type: str | None = Query(default=None, max_length=32),
    resource_id: uuid.UUID | None = Query(default=None),
    action: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    require_reader(principal)
    rows = audit.list_events(session, principal.org_id, resource_type=resource_type,
                             resource_id=resource_id, action=action, limit=limit)
    return {"total": len(rows), "items": [{
        "id": str(r.id), "action": r.action, "resource_type": r.resource_type,
        "resource_id": str(r.resource_id) if r.resource_id else None,
        "actor_id": str(r.actor_id) if r.actor_id else None,
        "detail": r.detail,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    } for r in rows]}


@router.get("/storage-objects")
def list_storage_objects(
    visit_id: uuid.UUID = Query(...),
    principal: Principal = Depends(get_principal), session: Session = Depends(get_db),
) -> dict:
    """S2-FILE 桩自证：撤回后这里应当只剩 evidence 类对象。"""
    require_reader(principal)
    rows = storage.list_for_visit(session, principal.org_id, visit_id)
    return {"visit_id": str(visit_id), "total": len(rows),
            "items": [{"storage_key": r.storage_key, "kind": r.kind,
                       "size_bytes": r.size_bytes} for r in rows]}
