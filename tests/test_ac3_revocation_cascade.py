"""验收③：撤回同意后存储桩中查不到对应录音与转写稿，纪要标记 consent_revoked。

"查不到" 是对存储桩状态的断言（对象行已删除、转写文本已清空），不是日志推断。
"""
from __future__ import annotations

import uuid

import sqlalchemy as sa

from app import storage
from app.models import (MinutesStatus, ReviewStatus, SaiMinutes, SaiRecording,
                        SaiRecordingTask, SaiStorageObject, SaiTranscript,
                        TaskStatus, TranscriptStatus)
from support import ORG_A, disclosure_segments, register, silent_segments, upload


def _keys(client, visit_id) -> dict[str, list[str]]:
    payload = client.get("/api/sai/storage-objects",
                         params={"visit_id": str(visit_id)}).json()
    grouped: dict[str, list[str]] = {}
    for item in payload["items"]:
        grouped.setdefault(item["kind"], []).append(item["storage_key"])
    return grouped


def _uploaded(client, visit_id, segments=None) -> dict:
    assert register(client, visit_id).status_code == 201
    response = upload(client, visit_id, segments if segments is not None
                      else disclosure_segments())
    assert response.status_code == 201, response.text
    return response.json()


def test_revocation_purges_recording_and_transcript_from_storage(client, session):
    visit_id = uuid.uuid4()
    body = _uploaded(client, visit_id)
    recording_id = uuid.UUID(body["recording"]["id"])
    keys = _keys(client, visit_id)
    assert len(keys["recording"]) == 1
    assert len(keys["transcript"]) == 1

    revoked = client.delete(f"/api/sai/visits/{visit_id}/recording-consent",
                            params={"reason": "对方电话撤回"})
    assert revoked.status_code == 200
    result = revoked.json()
    assert result["already_revoked"] is False
    assert len(result["deleted_storage_keys"]) == 2
    assert set(result["deleted_storage_keys"]) == {keys["recording"][0],
                                                  keys["transcript"][0]}
    assert result["purged_recording_ids"] == [str(recording_id)]
    assert len(result["purged_transcript_ids"]) == 1
    assert len(result["revoked_minutes_ids"]) == 1
    assert result["review_queue_size"] == 0

    # 存储桩里真的没有了
    for kind, values in keys.items():
        for key in values:
            assert storage.get(session, ORG_A, key) is None
            assert storage.exists(session, ORG_A, key) is False
    assert session.scalar(sa.select(sa.func.count()).select_from(SaiStorageObject)) == 0
    assert client.get("/api/sai/storage-objects",
                      params={"visit_id": str(visit_id)}).json()["total"] == 0

    # 录音行变墓碑，转写稿文本清空
    recording = session.get(SaiRecording, recording_id)
    assert recording.status == "deleted"
    assert recording.storage_key is None
    assert recording.purged_at is not None
    transcript = session.scalar(sa.select(SaiTranscript).where(
        SaiTranscript.recording_id == recording_id))
    assert transcript.status == TranscriptStatus.PURGED
    assert transcript.segments == []
    assert transcript.storage_key is None
    assert transcript.purged_at is not None


def test_minutes_are_marked_consent_revoked_and_leave_the_review_queue(client, session):
    visit_id = uuid.uuid4()
    _uploaded(client, visit_id)
    assert client.get("/api/sai/review-queue").json()["total"] == 1

    assert client.delete(f"/api/sai/visits/{visit_id}/recording-consent").status_code == 200

    minutes_list = client.get(f"/api/sai/visits/{visit_id}/minutes").json()["items"]
    assert len(minutes_list) == 1
    assert minutes_list[0]["status"] == MinutesStatus.CONSENT_REVOKED
    assert minutes_list[0]["review_status"] == ReviewStatus.REMOVED
    assert minutes_list[0]["consent_revoked_at"] is not None

    row = session.scalar(sa.select(SaiMinutes))
    assert row.removed_from_queue_at is not None
    assert client.get("/api/sai/review-queue").json()["total"] == 0


def test_revocation_marks_the_task_consent_revoked(client, session):
    visit_id = uuid.uuid4()
    _uploaded(client, visit_id)
    assert client.delete(f"/api/sai/visits/{visit_id}/recording-consent").status_code == 200

    task = session.scalar(sa.select(SaiRecordingTask))
    assert task.status == TaskStatus.CONSENT_REVOKED
    assert task.resolution == "consent_revoked"
    assert task.resolved_at is not None


def test_suspended_task_and_its_media_are_also_purged_on_revocation(client, session):
    visit_id = uuid.uuid4()
    body = _uploaded(client, visit_id, silent_segments())
    assert body["task"]["status"] == "consent_check_failed"
    assert _keys(client, visit_id)

    result = client.delete(f"/api/sai/visits/{visit_id}/recording-consent").json()
    assert len(result["deleted_storage_keys"]) == 2
    assert result["revoked_minutes_ids"] == []
    assert session.scalar(sa.select(sa.func.count()).select_from(SaiStorageObject)) == 0
    task = session.scalar(sa.select(SaiRecordingTask))
    assert task.status == TaskStatus.CONSENT_REVOKED


def test_revocation_is_idempotent(client, session):
    visit_id = uuid.uuid4()
    _uploaded(client, visit_id)
    first = client.delete(f"/api/sai/visits/{visit_id}/recording-consent").json()
    second_response = client.delete(f"/api/sai/visits/{visit_id}/recording-consent")
    assert second_response.status_code == 200
    second = second_response.json()
    assert second["already_revoked"] is True
    assert second["consent_id"] == first["consent_id"]
    assert second["deleted_storage_keys"] == []
    assert second["purged_recording_ids"] == []

    revoke_events = client.get("/api/sai/audit-events",
                               params={"resource_type": "sai_recording_consent",
                                       "action": "sai.recording_consent.revoked"}).json()
    assert revoke_events["total"] == 1
    assert session.get(SaiRecording, uuid.UUID(first["purged_recording_ids"][0])) is not None


def test_revocation_does_not_touch_another_visit(client, session):
    first_visit = uuid.uuid4()
    second_visit = uuid.uuid4()
    _uploaded(client, first_visit)
    _uploaded(client, second_visit)

    assert client.delete(f"/api/sai/visits/{first_visit}/recording-consent").status_code == 200

    left = client.get("/api/sai/visits/" + str(second_visit) + "/minutes").json()["items"]
    assert len(left) == 1
    assert left[0]["status"] == MinutesStatus.PENDING_REVIEW
    assert left[0]["review_status"] == ReviewStatus.QUEUED
    assert client.get("/api/sai/review-queue").json()["total"] == 1
    assert client.get("/api/sai/storage-objects",
                      params={"visit_id": str(second_visit)}).json()["total"] == 2
    assert session.query(SaiStorageObject).count() == 2


def test_revocation_of_unknown_visit_is_404(client):
    response = client.delete(f"/api/sai/visits/{uuid.uuid4()}/recording-consent")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "CONSENT_NOT_FOUND"


def test_revocation_is_org_scoped(client, other_org_client, session):
    org_a_visit = uuid.uuid4()
    org_b_visit = uuid.uuid4()
    _uploaded(client, org_a_visit)
    assert register(other_org_client, org_b_visit, statement_version="v1").status_code == 201
    assert upload(other_org_client, org_b_visit, disclosure_segments()).status_code == 201

    # ORG_B 撤不掉 ORG_A 的拜访
    assert other_org_client.delete(
        f"/api/sai/visits/{org_a_visit}/recording-consent").status_code == 404
    # ORG_A 的撤回不动 ORG_B 的对象
    assert client.delete(f"/api/sai/visits/{org_a_visit}/recording-consent").status_code == 200

    org_b_minutes = other_org_client.get(
        f"/api/sai/visits/{org_b_visit}/minutes").json()["items"]
    assert org_b_minutes[0]["status"] == MinutesStatus.PENDING_REVIEW
    assert other_org_client.get("/api/sai/storage-objects",
                                params={"visit_id": str(org_b_visit)}).json()["total"] == 2
