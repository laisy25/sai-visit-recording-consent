"""任务状态机：挂起后的两条出路（补书面证据 / 删除录音），以及不允许的越界。"""
from __future__ import annotations

import uuid

import sqlalchemy as sa

from app.models import (MinutesStatus, SaiRecording, SaiRecordingTask, SaiStorageObject,
                        TaskStatus)
from support import (ORG_A, disclosure_segments, register, silent_segments, upload)


def _suspended(client) -> tuple[uuid.UUID, dict]:
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201
    body = upload(client, visit_id, silent_segments()).json()
    assert body["task"]["status"] == "consent_check_failed"
    return visit_id, body


def test_written_supplement_resumes_the_suspended_task(client, session):
    visit_id, body = _suspended(client)

    supplement = register(client, visit_id, consent_method="written",
                          evidence_file_id=str(uuid.uuid4()))
    assert supplement.status_code == 201
    assert supplement.json()["superseded_consent_id"] is not None
    resumed = supplement.json()["resumed_task_ids"]
    assert resumed == [body["task"]["id"]]

    task = client.get(f"/api/sai/recording-tasks/{body['task']['id']}").json()["task"]
    assert task["status"] == "minutes_ready"
    assert task["resolution"] == "supplementary_consent"
    assert task["failure_reason"] is None
    assert task["resolved_at"] is not None

    minutes = client.get(f"/api/sai/visits/{visit_id}/minutes").json()["items"]
    assert len(minutes) == 1
    assert minutes[0]["status"] == MinutesStatus.PENDING_REVIEW
    assert client.get("/api/sai/review-queue").json()["total"] == 1

    events = client.get("/api/sai/audit-events",
                        params={"action": "sai.recording_task.resumed"}).json()
    assert events["total"] == 1


def test_message_supplement_also_resumes(client):
    visit_id, body = _suspended(client)
    supplement = register(client, visit_id, consent_method="message")
    assert supplement.json()["resumed_task_ids"] == [body["task"]["id"]]


def test_re_registering_verbal_does_not_resume(client, session):
    visit_id, body = _suspended(client)
    # 换一个职务，强制产生一条新的登记（相同载荷会走幂等分支，不触发恢复逻辑）
    again = register(client, visit_id, consent_method="verbal_recorded",
                     counterpart_role="园区财务负责人")
    assert again.status_code == 201
    assert again.json()["created"] is True
    assert again.json()["resumed_task_ids"] == []

    task = session.get(SaiRecordingTask, uuid.UUID(body["task"]["id"]))
    assert task.status == TaskStatus.CONSENT_CHECK_FAILED
    assert session.query(SaiStorageObject).count() == 2


def test_deleting_the_recording_is_the_other_remedy(client, session):
    visit_id, body = _suspended(client)
    recording_id = body["recording"]["id"]

    deleted = client.delete(f"/api/sai/visits/{visit_id}/recordings/{recording_id}")
    assert deleted.status_code == 200
    result = deleted.json()
    assert len(result["deleted_storage_keys"]) == 2
    assert result["task_status"] == "recording_deleted"

    assert session.query(SaiStorageObject).count() == 0
    recording = session.get(SaiRecording, uuid.UUID(recording_id))
    assert recording.status == "deleted"
    assert recording.storage_key is None
    task = session.get(SaiRecordingTask, uuid.UUID(body["task"]["id"]))
    assert task.status == TaskStatus.RECORDING_DELETED
    assert task.resolution == "recording_deleted"
    assert client.get("/api/sai/review-queue").json()["total"] == 0


def test_cannot_delete_a_recording_whose_minutes_are_generated(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201
    body = upload(client, visit_id, disclosure_segments()).json()
    assert body["task"]["status"] == "minutes_ready"

    refused = client.delete(
        f"/api/sai/visits/{visit_id}/recordings/{body['recording']['id']}")
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "INVALID_STATE"
    assert "revoke" in refused.json()["detail"]["message"]


def test_delete_unknown_recording_is_404(client):
    response = client.delete(f"/api/sai/visits/{uuid.uuid4()}/recordings/{uuid.uuid4()}")
    assert response.status_code == 404


def test_delete_recording_is_org_scoped(client, other_org_client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201
    body = upload(client, visit_id, silent_segments()).json()
    response = other_org_client.delete(
        f"/api/sai/visits/{visit_id}/recordings/{body['recording']['id']}")
    assert response.status_code == 404


def test_cannot_delete_twice(client):
    visit_id, body = _suspended(client)
    path = f"/api/sai/visits/{visit_id}/recordings/{body['recording']['id']}"
    assert client.delete(path).status_code == 200
    second = client.delete(path)
    assert second.status_code == 409


def test_resume_then_revoke_ends_in_consent_revoked(client):
    visit_id, body = _suspended(client)
    assert register(client, visit_id, consent_method="written").json()["resumed_task_ids"]
    assert client.delete(f"/api/sai/visits/{visit_id}/recording-consent").status_code == 200

    task = client.get(f"/api/sai/recording-tasks/{body['task']['id']}").json()["task"]
    assert task["status"] == "consent_revoked"
    assert task["resolution"] == "consent_revoked"
    minutes = client.get(f"/api/sai/visits/{visit_id}/minutes").json()["items"]
    assert minutes[0]["status"] == MinutesStatus.CONSENT_REVOKED


def test_idempotency_keys_are_scoped_per_org(client, other_org_client, session):
    org_a_visit = uuid.uuid4()
    org_b_visit = uuid.uuid4()
    assert register(client, org_a_visit).status_code == 201
    assert register(other_org_client, org_b_visit).status_code == 201

    key = "shared-key-2027-0001"
    a = upload(client, org_a_visit, disclosure_segments(), idempotency_key=key)
    b = upload(other_org_client, org_b_visit, disclosure_segments(), idempotency_key=key)
    assert a.status_code == 201 and a.json()["created"] is True
    assert b.status_code == 201 and b.json()["created"] is True
    assert a.json()["recording"]["id"] != b.json()["recording"]["id"]

    rows = list(session.scalars(sa.select(SaiRecording)).all())
    assert len(rows) == 2
    assert {row.org_id for row in rows} == {ORG_A, rows[1].org_id}


def test_task_listing_is_org_scoped(client, other_org_client):
    visit_id, _ = _suspended(client)
    assert other_org_client.get(
        f"/api/sai/visits/{visit_id}/recording-tasks").json()["items"] == []
    assert client.get(
        f"/api/sai/visits/{visit_id}/recording-tasks").json()["items"]
