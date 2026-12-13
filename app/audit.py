"""S2-AUDIT write stub.

Production replaces ``record`` with a call to the S2-AUDIT service; the payload
shape (action / resource_type / resource_id / actor / detail) stays the same, so
the swap touches only this module.  ``list_events`` exists for tests and for the
admin read-back endpoint; it is not part of the production write path.
"""
from __future__ import annotations

import uuid
from typing import Any, Sequence

import sqlalchemy as sa
from sqlalchemy.orm import Session

from .iam import Principal
from .models import SaiAuditLog


class Action:
    CONSENT_REGISTERED = "sai.recording_consent.registered"
    CONSENT_SUPERSEDED = "sai.recording_consent.superseded"
    CONSENT_REVOKED = "sai.recording_consent.revoked"
    RECORDING_UPLOADED = "sai.recording.uploaded"
    RECORDING_DELETED = "sai.recording.deleted"
    TASK_SUSPENDED = "sai.recording_task.suspended"
    TASK_RESUMED = "sai.recording_task.resumed"
    MINUTES_CREATED = "sai.minutes.created"
    MINUTES_REVOKED = "sai.minutes.consent_revoked"
    STATEMENT_VERSION_PUBLISHED = "sai.statement_version.published"
    CONSENT_CONFIG_UPDATED = "sai.consent_config.updated"


def record(session: Session, *, principal: Principal, action: str, resource_type: str,
           resource_id: uuid.UUID | None, detail: dict[str, Any] | None = None,
           site_id: uuid.UUID | None = None) -> SaiAuditLog:
    row = SaiAuditLog(
        id=uuid.uuid4(), org_id=principal.org_id,
        site_id=site_id or principal.site_id,
        action=action, resource_type=resource_type, resource_id=resource_id,
        actor_id=principal.actor_id, detail=detail or {},
        created_by=principal.actor_id)
    session.add(row)
    session.flush()
    return row


def list_events(session: Session, org_id: uuid.UUID, *, resource_type: str | None = None,
                resource_id: uuid.UUID | None = None, action: str | None = None,
                limit: int = 50) -> Sequence[SaiAuditLog]:
    stmt = sa.select(SaiAuditLog).where(SaiAuditLog.org_id == org_id)
    if resource_type:
        stmt = stmt.where(SaiAuditLog.resource_type == resource_type)
    if resource_id:
        stmt = stmt.where(SaiAuditLog.resource_id == resource_id)
    if action:
        stmt = stmt.where(SaiAuditLog.action == action)
    return session.scalars(
        stmt.order_by(SaiAuditLog.created_at.asc(), SaiAuditLog.id.asc()).limit(limit)).all()


def count(session: Session, org_id: uuid.UUID, **filters: Any) -> int:
    return len(list_events(session, org_id, limit=10000, **filters))
