r"""Recording upload, disclosure check, task resolution and deletion.

The upload endpoint is the enforcement point of the work order: consent is
checked *before* a single byte is registered in storage, so an unauthorised
recording can never exist even transiently (412 ``CONSENT_REQUIRED``).

Task lifecycle::

    upload --(consent_method != verbal_recorded)------------> minutes_ready
           \--(verbal_recorded)--> consent_check_failed --(书面/消息补证)--> minutes_ready
                                                   \--(删除录音)--> recording_deleted
    any online state --(撤回同意)--> consent_revoked
"""
from __future__ import annotations

import json
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from . import audit, consent as consent_module, detection, errors, minutes, storage
from .config import get_settings
from .iam import Principal
from .models import (ConsentMethod, MinutesStatus, RecordingStatus, SaiMinutes,
                     SaiRecording, SaiRecordingConsent, SaiRecordingTask, SaiTranscript,
                     TaskStatus, TranscriptStatus, utcnow)
from .schemas import RecordingUpload


def upload(session: Session, principal: Principal, visit_id: uuid.UUID,
           payload: RecordingUpload) -> dict[str, Any]:
    settings = get_settings()
    if payload.size_bytes > settings.max_upload_bytes:
        raise errors.ApiError(413, errors.PAYLOAD_TOO_LARGE,
                              f"recording exceeds {settings.max_upload_bytes} bytes",
                              size_bytes=payload.size_bytes)

    consent = consent_module.active_consent(session, principal.org_id, visit_id)
    if consent is None:
        state = consent_module.consent_state(session, principal.org_id, visit_id)
        raise errors.ApiError(
            412, errors.CONSENT_REQUIRED,
            "register recording consent (已告知对方并取得同意) before uploading audio",
            visit_id=str(visit_id), consent_state=state,
            hint="POST /api/sai/visits/{visit_id}/recording-consent")

    if payload.idempotency_key:
        existing = session.scalar(sa.select(SaiRecording).where(
            SaiRecording.org_id == principal.org_id,
            SaiRecording.idempotency_key == payload.idempotency_key))
        if existing is not None:
            return _replay(session, existing)

    policy = consent_module.resolve_policy(session, principal.org_id)
    now = utcnow()

    rec_key = storage.recording_key(principal.org_id, visit_id)
    storage.put(session, org_id=principal.org_id, site_id=principal.site_id,
                visit_id=visit_id, key=rec_key, kind="recording",
                size_bytes=payload.size_bytes, actor_id=principal.actor_id)

    segments = [segment.model_dump(exclude_none=True) for segment in payload.transcript_segments]
    transcript_payload = json.dumps(segments, ensure_ascii=False).encode("utf-8")
    tr_key = storage.transcript_key(principal.org_id, visit_id)
    storage.put(session, org_id=principal.org_id, site_id=principal.site_id,
                visit_id=visit_id, key=tr_key, kind="transcript",
                size_bytes=len(transcript_payload), actor_id=principal.actor_id)

    recording = SaiRecording(
        id=uuid.uuid4(), org_id=principal.org_id, site_id=principal.site_id,
        visit_id=visit_id, storage_key=rec_key,
        original_filename=payload.original_filename, content_type=payload.content_type,
        duration_seconds=payload.duration_seconds, size_bytes=payload.size_bytes,
        checksum=payload.checksum, idempotency_key=payload.idempotency_key,
        status=RecordingStatus.ONLINE,
        created_by=principal.actor_id, created_at=now, updated_at=now)
    transcript = SaiTranscript(
        id=uuid.uuid4(), org_id=principal.org_id, site_id=principal.site_id,
        recording_id=recording.id, visit_id=visit_id, storage_key=tr_key,
        segments=segments, status=TranscriptStatus.PRODUCED, produced_at=now,
        created_by=principal.actor_id, created_at=now, updated_at=now)
    session.add_all([recording, transcript])
    session.flush()

    check_required = consent.consent_method == ConsentMethod.VERBAL_RECORDED
    task = SaiRecordingTask(
        id=uuid.uuid4(), org_id=principal.org_id, site_id=principal.site_id,
        recording_id=recording.id, visit_id=visit_id,
        status=TaskStatus.CONSENT_CHECK_FAILED if check_required else TaskStatus.MINUTES_READY,
        consent_method=consent.consent_method, check_required=check_required,
        check_window_seconds=policy.window_seconds, keyword_hits=[],
        created_by=principal.actor_id, created_at=now, updated_at=now)
    session.add(task)
    session.flush()

    audit.record(session, principal=principal,
                 action=audit.Action.RECORDING_UPLOADED, resource_type="sai_recording",
                 resource_id=recording.id,
                 detail={"visit_id": str(visit_id),
                         "consent_id": str(consent.id),
                         "consent_method": consent.consent_method,
                         "size_bytes": payload.size_bytes,
                         "duration_seconds": payload.duration_seconds,
                         "idempotency_key": payload.idempotency_key,
                         "check_required": check_required},
                 site_id=principal.site_id)

    minutes_row: SaiMinutes | None = None
    if check_required:
        result = detection.detect_disclosure(segments, keywords=policy.keywords,
                                             window_seconds=policy.window_seconds)
        task.checked_at = now
        task.updated_at = now
        if result.found:
            task.status = TaskStatus.MINUTES_READY
            task.keyword_hits = [hit.as_dict() for hit in result.hits]
            task.resolved_at = now
            task.resolution = "disclosure_found"
        else:
            task.status = TaskStatus.CONSENT_CHECK_FAILED
            task.keyword_hits = []
            task.failure_reason = "DISCLOSURE_NOT_FOUND"
            recording.status = RecordingStatus.CONSENT_CHECK_FAILED
            audit.record(session, principal=principal,
                         action=audit.Action.TASK_SUSPENDED, resource_type="sai_recording_task",
                         resource_id=task.id,
                         detail={"visit_id": str(visit_id),
                                 "reason": "DISCLOSURE_NOT_FOUND",
                                 "window_seconds": policy.window_seconds,
                                 "keywords": list(policy.keywords),
                                 "keywords_source": policy.source,
                                 "scanned_segments": result.scanned_segments},
                         site_id=principal.site_id)
    else:
        task.checked_at = now
        task.resolved_at = now
        task.resolution = "non_verbal_consent"

    if task.status == TaskStatus.MINUTES_READY:
        minutes_row = minutes.build(session, principal=principal, visit_id=visit_id,
                                    recording_id=recording.id, segments=segments,
                                    consent_method=consent.consent_method,
                                    transcript_id=transcript.id)
    session.flush()
    return {"recording": recording, "task": task,
            "minutes_id": minutes_row.id if minutes_row else None, "created": True}


def _replay(session: Session, existing: SaiRecording) -> dict[str, Any]:
    """Same Idempotency-Key -> same recording, no second storage object, no second task."""
    task = session.scalar(sa.select(SaiRecordingTask).where(
        SaiRecordingTask.recording_id == existing.id).order_by(
        SaiRecordingTask.created_at.desc()).limit(1))
    minute = session.scalar(sa.select(SaiMinutes).where(
        SaiMinutes.recording_id == existing.id,
        SaiMinutes.deleted_at.is_(None)).limit(1))
    return {"recording": existing, "task": task,
            "minutes_id": minute.id if minute else None, "created": False}


def delete_recording(session: Session, principal: Principal,
                     recording_id: uuid.UUID) -> dict[str, Any]:
    recording = session.scalar(sa.select(SaiRecording).where(
        SaiRecording.id == recording_id,
        SaiRecording.org_id == principal.org_id,
        SaiRecording.deleted_at.is_(None)))
    if recording is None:
        raise errors.ApiError(404, errors.NOT_FOUND, f"recording {recording_id} not found")
    if recording.status == RecordingStatus.DELETED:
        raise errors.ApiError(409, errors.INVALID_STATE, "recording already deleted")

    task = session.scalar(sa.select(SaiRecordingTask).where(
        SaiRecordingTask.recording_id == recording.id).order_by(
        SaiRecordingTask.created_at.desc()).limit(1))
    if task is not None and task.status == TaskStatus.MINUTES_READY:
        raise errors.ApiError(
            409, errors.INVALID_STATE,
            "minutes were already generated from this recording; revoke the consent instead of deleting the audio",
            task_status=task.status)

    now = utcnow()
    deleted_keys: list[str] = []
    if recording.storage_key and storage.delete(session, principal.org_id, recording.storage_key):
        deleted_keys.append(recording.storage_key)
    transcripts = list(session.scalars(sa.select(SaiTranscript).where(
        SaiTranscript.recording_id == recording.id,
        SaiTranscript.deleted_at.is_(None))).all())
    for transcript in transcripts:
        if transcript.storage_key and storage.delete(session, principal.org_id,
                                                      transcript.storage_key):
            deleted_keys.append(transcript.storage_key)
        transcript.segments = []
        transcript.storage_key = None
        transcript.status = TranscriptStatus.PURGED
        transcript.purged_at = now
        transcript.updated_at = now
    recording.status = RecordingStatus.DELETED
    recording.storage_key = None
    recording.purged_at = now
    recording.updated_at = now
    if task is not None:
        task.status = TaskStatus.RECORDING_DELETED
        task.resolved_at = now
        task.resolution = "recording_deleted"
        task.updated_at = now
    audit.record(session, principal=principal,
                 action=audit.Action.RECORDING_DELETED, resource_type="sai_recording",
                 resource_id=recording.id,
                 detail={"visit_id": str(recording.visit_id),
                         "deleted_storage_keys": deleted_keys,
                         "reason": "consent_check_failed_remedy"},
                 site_id=principal.site_id)
    session.flush()
    return {"recording_id": recording.id, "deleted_storage_keys": deleted_keys,
            "task_status": task.status if task else None}


def task_as_dict(task: SaiRecordingTask) -> dict[str, Any]:
    return {
        "id": str(task.id), "recording_id": str(task.recording_id),
        "visit_id": str(task.visit_id), "status": task.status,
        "consent_method": task.consent_method, "check_required": task.check_required,
        "check_window_seconds": task.check_window_seconds,
        "keyword_hits": task.keyword_hits or [], "failure_reason": task.failure_reason,
        "checked_at": task.checked_at.isoformat() if task.checked_at else None,
        "resolved_at": task.resolved_at.isoformat() if task.resolved_at else None,
        "resolution": task.resolution,
    }


def recording_as_dict(recording: SaiRecording) -> dict[str, Any]:
    return {
        "id": str(recording.id), "visit_id": str(recording.visit_id),
        "original_filename": recording.original_filename, "status": recording.status,
        "duration_seconds": recording.duration_seconds,
        "size_bytes": recording.size_bytes,
        "purged_at": recording.purged_at.isoformat() if recording.purged_at else None,
        "storage_key": recording.storage_key,
    }
