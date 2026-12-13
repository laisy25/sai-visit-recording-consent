"""Minutes generation (纪要).

Deterministic by design: the same transcript always produces the same minutes, so
a re-run after a supplement does not silently rewrite a reviewer's queue item.
Production replaces ``_compose`` with the LLM summariser; the row shape and the
``sai.minutes.created`` audit event stay identical.
"""
from __future__ import annotations

import uuid
from typing import Any, Sequence

from sqlalchemy.orm import Session

from . import audit
from .iam import Principal
from .models import (MinutesStatus, ReviewStatus, SaiMinutes, TranscriptStatus,
                     utcnow)

METHOD_LABEL = {
    "verbal_recorded": "录音开头口头告知",
    "written": "书面同意",
    "message": "消息确认",
}

MAX_BULLETS = 6
MAX_BULLET_CHARS = 120


def _compose(segments: Sequence[dict]) -> tuple[str, list[str]]:
    bullets: list[str] = []
    for segment in sorted(segments, key=lambda s: int(s.get("start_ms", 0))):
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        bullets.append(text[:MAX_BULLET_CHARS])
        if len(bullets) >= MAX_BULLETS:
            break
    return "\n".join(bullets), bullets


def build(session: Session, *, principal: Principal, visit_id: uuid.UUID,
          recording_id: uuid.UUID | None, segments: Sequence[dict],
          consent_method: str, transcript_id: uuid.UUID | None = None) -> SaiMinutes:
    body, bullets = _compose(segments)
    header = (f"本纪要依据已告知同意的拜访录音整理（告知方式："
              f"{METHOD_LABEL.get(consent_method, consent_method)}）。")
    summary = header + "\n\n" + (body if bullets else "（转写稿无可提取内容，待人工补录）")
    row = SaiMinutes(
        id=uuid.uuid4(), org_id=principal.org_id, site_id=principal.site_id,
        recording_id=recording_id, visit_id=visit_id,
        title=f"拜访纪要 · {str(visit_id)[:8]}",
        summary=summary, status=MinutesStatus.PENDING_REVIEW,
        review_status=ReviewStatus.QUEUED,
        created_by=principal.actor_id, created_at=utcnow(), updated_at=utcnow())
    session.add(row)
    session.flush()
    audit.record(session, principal=principal,
                 action=audit.Action.MINUTES_CREATED, resource_type="sai_minutes",
                 resource_id=row.id,
                 detail={"visit_id": str(visit_id),
                         "recording_id": str(recording_id) if recording_id else None,
                         "transcript_id": str(transcript_id) if transcript_id else None,
                         "consent_method": consent_method,
                         "bullets": len(bullets)},
                 site_id=principal.site_id)
    return row


def find_for_visit(session: Session, org_id: uuid.UUID, visit_id: uuid.UUID) -> list[SaiMinutes]:
    import sqlalchemy as sa
    return list(session.scalars(
        sa.select(SaiMinutes).where(SaiMinutes.org_id == org_id,
                                    SaiMinutes.visit_id == visit_id,
                                    SaiMinutes.deleted_at.is_(None))
        .order_by(SaiMinutes.created_at)).all())


def review_queue(session: Session, org_id: uuid.UUID) -> list[SaiMinutes]:
    import sqlalchemy as sa
    return list(session.scalars(
        sa.select(SaiMinutes).where(SaiMinutes.org_id == org_id,
                                    SaiMinutes.review_status == ReviewStatus.QUEUED,
                                    SaiMinutes.deleted_at.is_(None))
        .order_by(SaiMinutes.created_at)).all())


def as_dict(row: SaiMinutes) -> dict[str, Any]:
    return {
        "id": str(row.id), "visit_id": str(row.visit_id),
        "recording_id": str(row.recording_id) if row.recording_id else None,
        "title": row.title, "summary": row.summary, "status": row.status,
        "review_status": row.review_status,
        "consent_revoked_at": row.consent_revoked_at.isoformat() if row.consent_revoked_at else None,
    }


def is_purged(transcript_status: str) -> bool:
    return transcript_status == TranscriptStatus.PURGED
