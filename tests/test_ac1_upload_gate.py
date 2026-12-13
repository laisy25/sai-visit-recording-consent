"""验收①：未登记同意直接上传录音返回 412 CONSENT_REQUIRED（接口测试）。

闸门必须在写任何东西之前拦住：本文件同时断言「没有录音行、没有对象、没有任务」
这三个零副作用，否则 412 只是一个装饰性的状态码。
"""
from __future__ import annotations

import uuid

import sqlalchemy as sa

from app.models import (SaiMinutes, SaiRecording, SaiRecordingTask, SaiStorageObject,
                        SaiTranscript)
from support import ORG_A, ORG_B, auth_headers, register, upload


def _count(session, model) -> int:
    return session.scalar(sa.select(sa.func.count()).select_from(model)) or 0


def test_upload_without_consent_returns_412(client, session):
    visit_id = uuid.uuid4()
    response = upload(client, visit_id)

    assert response.status_code == 412
    detail = response.json()["detail"]
    assert detail["code"] == "CONSENT_REQUIRED"
    assert detail["visit_id"] == str(visit_id)
    assert detail["consent_state"] == "missing"
    assert "recording-consent" in detail["hint"]

    # 零副作用：没有半条录音、没有一个对象、没有任务
    assert _count(session, SaiRecording) == 0
    assert _count(session, SaiTranscript) == 0
    assert _count(session, SaiRecordingTask) == 0
    assert _count(session, SaiStorageObject) == 0
    assert _count(session, SaiMinutes) == 0


def test_412_body_never_leaks_a_recording_id(client, session):
    response = upload(client, uuid.uuid4())
    body = response.json()
    assert "recording" not in body
    assert "storage_key" not in response.text
    assert _count(session, SaiRecording) == 0


def test_upload_after_revocation_returns_412_again(client, session):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201
    assert upload(client, visit_id).status_code == 201

    revoked = client.delete(f"/api/sai/visits/{visit_id}/recording-consent",
                            params={"reason": "对方当场撤回"})
    assert revoked.status_code == 200

    again = upload(client, visit_id)
    assert again.status_code == 412
    assert again.json()["detail"]["consent_state"] == "revoked"
    # 撤回后新增的上传同样不落地
    assert _count(session, SaiRecording) == 1


def test_consent_for_another_visit_does_not_unlock_this_one(client):
    consented = uuid.uuid4()
    other = uuid.uuid4()
    assert register(client, consented).status_code == 201

    response = upload(client, other)
    assert response.status_code == 412
    assert response.json()["detail"]["consent_state"] == "missing"


def test_consent_in_another_org_does_not_unlock(client, admin_client, other_org_client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201

    cross = other_org_client.post(
        f"/api/sai/visits/{visit_id}/recordings",
        json={"original_filename": "x.m4a", "duration_seconds": 60, "size_bytes": 100,
              "transcript_segments": []})
    assert cross.status_code == 412
    assert cross.json()["detail"]["consent_state"] == "missing"


def test_upload_succeeds_once_consent_is_registered(client, session):
    visit_id = uuid.uuid4()
    registered = register(client, visit_id)
    assert registered.status_code == 201
    consent = registered.json()["consent"]
    assert consent["consent_method"] == "verbal_recorded"
    assert consent["acknowledged"] is True
    assert consent["statement_version"] == "v1"
    assert consent["statement_text"].startswith("我已告知对方")

    response = upload(client, visit_id)
    assert response.status_code == 201
    body = response.json()
    assert body["created"] is True
    assert body["recording"]["storage_key"].startswith("sai/")
    assert body["task"]["visit_id"] == str(visit_id)

    assert _count(session, SaiRecording) == 1
    assert _count(session, SaiTranscript) == 1
    # 录音对象 + 转写稿对象
    assert _count(session, SaiStorageObject) == 2


def test_acknowledgement_checkbox_is_mandatory(client, session):
    visit_id = uuid.uuid4()
    response = register(client, visit_id, acknowledged=False)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "CONSENT_ACK_REQUIRED"
    assert session.scalar(sa.select(sa.func.count()).select_from(SaiRecording)) == 0
    # 没登记成功，所以上传仍然是 412
    assert upload(client, visit_id).status_code == 412


def test_unknown_consent_method_is_rejected(client):
    response = register(client, uuid.uuid4(), consent_method="handshake")
    assert response.status_code == 422
    codes = [item["loc"][-1] for item in response.json()["detail"]]
    assert "consent_method" in codes


def test_unauthenticated_requests_are_rejected(anon_client):
    visit_id = uuid.uuid4()
    assert anon_client.post(f"/api/sai/visits/{visit_id}/recordings",
                            json={"original_filename": "x.m4a", "duration_seconds": 1,
                                  "size_bytes": 1}).status_code == 401
    assert anon_client.post(
        f"/api/sai/visits/{visit_id}/recording-consent",
        json={"consent_method": "verbal_recorded", "acknowledged": True,
              "counterpart_role": "园区行政主管", "statement_version": "v1"}).status_code == 401


def test_role_without_consent_permission_is_403(client):
    forbidden = auth_headers(roles="knowledge_editor")
    visit_id = uuid.uuid4()
    assert client.post(
        f"/api/sai/visits/{visit_id}/recording-consent", headers=forbidden,
        json={"consent_method": "written", "acknowledged": True,
              "counterpart_role": "园区行政主管", "statement_version": "v1"}).status_code == 403
    assert client.post(
        f"/api/sai/visits/{visit_id}/recordings", headers=forbidden,
        json={"original_filename": "x.m4a", "duration_seconds": 1,
              "size_bytes": 1}).status_code == 403


def test_oversized_upload_is_413_after_consent(client, monkeypatch):
    monkeypatch.setenv("SAI_MAX_UPLOAD_BYTES", "1024")
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201

    response = upload(client, visit_id, size_bytes=4096)
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "PAYLOAD_TOO_LARGE"


def test_same_idempotency_key_replays_instead_of_duplicating(client, session):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201
    first = upload(client, visit_id, idempotency_key="visit-7f3a-upload-01")
    assert first.status_code == 201 and first.json()["created"] is True

    second = upload(client, visit_id, idempotency_key="visit-7f3a-upload-01")
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["recording"]["id"] == first.json()["recording"]["id"]

    assert _count(session, SaiRecording) == 1
    assert _count(session, SaiStorageObject) == 2


def test_upload_path_is_org_scoped_in_the_database(client, session):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201
    assert upload(client, visit_id).status_code == 201

    rows = list(session.scalars(sa.select(SaiRecording)).all())
    assert [row.org_id for row in rows] == [ORG_A]
    assert rows[0].org_id != ORG_B
