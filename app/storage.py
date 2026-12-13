"""S2-FILE / object-storage stub.

Production: swap the three functions for the object-storage SDK calls with the
same signature (``put`` returns the key, ``delete`` returns whether a key was
removed, ``exists`` answers from a HEAD request).  The stub keeps object metadata
in ``sai_storage_object`` so "the recording and transcript are really gone after
revocation" is an assertion over stored state, not over a log line.
"""
from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.orm import Session

from .models import SaiStorageObject, new_uuid, utcnow


def recording_key(org_id: uuid.UUID, visit_id: uuid.UUID) -> str:
    return f"sai/{org_id}/{visit_id}/recording/{new_uuid().hex}.m4a"


def transcript_key(org_id: uuid.UUID, visit_id: uuid.UUID) -> str:
    return f"sai/{org_id}/{visit_id}/transcript/{new_uuid().hex}.json"


def put(session: Session, *, org_id: uuid.UUID, site_id: uuid.UUID, visit_id: uuid.UUID,
        key: str, kind: str, size_bytes: int, actor_id: uuid.UUID | None) -> SaiStorageObject:
    row = SaiStorageObject(
        id=uuid.uuid4(), org_id=org_id, site_id=site_id, visit_id=visit_id,
        storage_key=key, kind=kind, size_bytes=size_bytes,
        created_by=actor_id, created_at=utcnow(), updated_at=utcnow())
    session.add(row)
    session.flush()
    return row


def get(session: Session, org_id: uuid.UUID, key: str) -> SaiStorageObject | None:
    return session.scalar(sa.select(SaiStorageObject).where(
        SaiStorageObject.org_id == org_id, SaiStorageObject.storage_key == key))


def exists(session: Session, org_id: uuid.UUID, key: str) -> bool:
    return get(session, org_id, key) is not None


def delete(session: Session, org_id: uuid.UUID, key: str) -> bool:
    row = get(session, org_id, key)
    if row is None:
        return False
    session.delete(row)
    session.flush()
    return True


def list_for_visit(session: Session, org_id: uuid.UUID, visit_id: uuid.UUID,
                   kind: str | None = None) -> list[SaiStorageObject]:
    stmt = sa.select(SaiStorageObject).where(
        SaiStorageObject.org_id == org_id, SaiStorageObject.visit_id == visit_id)
    if kind:
        stmt = stmt.where(SaiStorageObject.kind == kind)
    return list(session.scalars(stmt.order_by(SaiStorageObject.kind)).all())


def purge_visit(session: Session, org_id: uuid.UUID, visit_id: uuid.UUID,
                kinds: tuple[str, ...] = ("recording", "transcript")) -> list[str]:
    """Delete every object of the given kinds for a visit; returns deleted keys."""
    removed: list[str] = []
    for row in list_for_visit(session, org_id, visit_id):
        if row.kind in kinds:
            session.delete(row)
            removed.append(row.storage_key)
    session.flush()
    return removed
