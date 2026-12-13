"""同意登记的契约：勾选、声明版本、职务脱敏、改登记、版本快照。"""
from __future__ import annotations

import uuid

import sqlalchemy as sa

from app.models import SaiRecordingConsent
from support import ACTOR, register


def test_registration_snapshots_the_statement_text(client, session, admin_client):
    visit_id = uuid.uuid4()
    first = register(client, visit_id)
    assert first.status_code == 201
    original_text = first.json()["consent"]["statement_text"]

    # 管理员发布 v2 之后，v1 的历史同意仍然保存当时那段文本
    assert admin_client.post("/api/sai/statement-versions", json={
        "version": "v2",
        "statement_text": "第二版虚构声明：本次沟通将录音并用于整理纪要，对方已确认。",
        "activate": True,
    }).status_code == 201

    stored = client.get(f"/api/sai/visits/{visit_id}/recording-consent").json()["consent"]
    assert stored["statement_version"] == "v1"
    assert stored["statement_text"] == original_text


def test_unknown_statement_version_is_rejected(client):
    response = register(client, uuid.uuid4(), statement_version="v404")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "STATEMENT_VERSION_UNKNOWN"


def test_inactive_statement_version_is_rejected(client, admin_client):
    assert admin_client.post("/api/sai/statement-versions", json={
        "version": "v2",
        "statement_text": "第二版虚构声明：本次沟通将录音并用于整理纪要，对方已确认。",
        "activate": True,
    }).status_code == 201

    stale = register(client, uuid.uuid4(), statement_version="v1")
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "STATEMENT_VERSION_INACTIVE"

    fresh = register(client, uuid.uuid4(), statement_version="v2")
    assert fresh.status_code == 201


def test_only_one_statement_version_is_active(admin_client):
    assert admin_client.post("/api/sai/statement-versions", json={
        "version": "v2", "statement_text": "第二版虚构声明：本次沟通将录音，对方已同意。",
        "activate": True}).status_code == 201

    active = admin_client.get("/api/sai/statement-versions/active").json()["statement"]
    assert active["version"] == "v2"
    listed = admin_client.get("/api/sai/statement-versions").json()["items"]
    assert [item["version"] for item in listed] == ["v1", "v2"]
    assert [item["is_active"] for item in listed] == [False, True]


def test_duplicate_statement_version_is_409(admin_client):
    response = admin_client.post("/api/sai/statement-versions", json={
        "version": "v1", "statement_text": "重复版本号不该建出第二行同版本声明文本。"})
    assert response.status_code == 409


def test_counterpart_role_must_be_a_role_not_a_person(client):
    with_digits = register(client, uuid.uuid4(), counterpart_role="张经理 13800000000")
    assert with_digits.status_code == 422
    too_short = register(client, uuid.uuid4(), counterpart_role="张")
    assert too_short.status_code == 422


def test_counterpart_role_is_trimmed(client):
    response = register(client, uuid.uuid4(), counterpart_role="  园区行政主管  ")
    assert response.status_code == 201
    assert response.json()["consent"]["counterpart_role"] == "园区行政主管"


def test_confirmed_by_defaults_to_the_actor_and_can_be_overridden(client):
    default = register(client, uuid.uuid4())
    assert default.json()["consent"]["confirmed_by"] == str(ACTOR)

    delegated = register(client, uuid.uuid4(), confirmed_by=str(uuid.uuid4()))
    assert delegated.json()["consent"]["confirmed_by"] != str(ACTOR)


def test_evidence_file_id_is_optional_and_stored_when_given(client):
    without = register(client, uuid.uuid4())
    assert without.json()["consent"]["evidence_file_id"] is None

    evidence = uuid.uuid4()
    with_evidence = register(client, uuid.uuid4(), consent_method="written",
                             evidence_file_id=str(evidence))
    assert with_evidence.json()["consent"]["evidence_file_id"] == str(evidence)


def test_consent_at_can_be_backdated(client):
    response = register(client, uuid.uuid4(), consent_at="2027-01-05T09:30:00")
    assert response.status_code == 201
    assert response.json()["consent"]["consent_at"].startswith("2027-01-05T09:30:00")


def test_same_payload_twice_is_idempotent(client, session):
    visit_id = uuid.uuid4()
    first = register(client, visit_id)
    second = register(client, visit_id)
    assert first.status_code == 201 and first.json()["created"] is True
    assert second.status_code == 200 and second.json()["created"] is False
    assert second.json()["consent"]["id"] == first.json()["consent"]["id"]
    assert session.scalar(sa.select(sa.func.count()).select_from(SaiRecordingConsent)) == 1


def test_new_method_replaces_the_previous_consent(client, session):
    visit_id = uuid.uuid4()
    first = register(client, visit_id, consent_method="verbal_recorded")
    second = register(client, visit_id, consent_method="written",
                      evidence_file_id=str(uuid.uuid4()))
    assert second.status_code == 201
    assert second.json()["superseded_consent_id"] == first.json()["consent"]["id"]

    rows = list(session.scalars(sa.select(SaiRecordingConsent).order_by(
        SaiRecordingConsent.created_at)).all())
    assert len(rows) == 2
    assert rows[0].deleted_at is not None
    assert rows[1].deleted_at is None
    active = client.get(f"/api/sai/visits/{visit_id}/recording-consent").json()["consent"]
    assert active["consent_method"] == "written"


def test_get_consent_without_registration_is_404_with_state(client):
    response = client.get(f"/api/sai/visits/{uuid.uuid4()}/recording-consent")
    assert response.status_code == 404
    detail = response.json()["detail"]
    assert detail["code"] == "CONSENT_NOT_FOUND"
    assert detail["consent_state"] == "missing"


def test_get_consent_after_revocation_is_404_with_revoked_state(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201
    assert client.delete(f"/api/sai/visits/{visit_id}/recording-consent").status_code == 200

    response = client.get(f"/api/sai/visits/{visit_id}/recording-consent")
    assert response.status_code == 404
    assert response.json()["detail"]["consent_state"] == "revoked"


def test_consent_rows_are_org_scoped(client, other_org_client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201
    assert other_org_client.get(
        f"/api/sai/visits/{visit_id}/recording-consent").status_code == 404


def test_statement_versions_are_org_scoped(client, admin_client, other_org_client):
    assert admin_client.post("/api/sai/statement-versions", json={
        "version": "v7", "statement_text": "本组织第七版虚构声明，仅本组织可见与可用。"}).status_code == 201
    assert client.get("/api/sai/statement-versions/active").json()["statement"]["version"] == "v7"
    # ORG_B 只看到自己的 v1，看不到 ORG_A 的 v7
    other = other_org_client.get("/api/sai/statement-versions").json()["items"]
    assert [item["version"] for item in other] == ["v1"]


def test_non_admin_cannot_publish_statements_or_change_config(client):
    statement = client.post("/api/sai/statement-versions", json={
        "version": "v3", "statement_text": "业务员不该能改同意声明文本，这条断言守这一条。"})
    assert statement.status_code == 403
    assert statement.json()["detail"]["code"] == "FORBIDDEN_ROLE"

    config = client.put("/api/sai/consent-config",
                        json={"window_seconds": 10, "keywords": ["保密"]})
    assert config.status_code == 403


def test_statement_text_length_is_validated(admin_client):
    too_short = admin_client.post("/api/sai/statement-versions",
                                  json={"version": "v5", "statement_text": "太短"})
    assert too_short.status_code == 422
    assert admin_client.get("/api/sai/statement-versions/active").json()["statement"]["version"] == "v1"


def test_active_statement_is_available_to_sales(client):
    response = client.get("/api/sai/statement-versions/active")
    assert response.status_code == 200
    assert response.json()["statement"]["version"] == "v1"
    assert "录音" in response.json()["statement"]["statement_text"]
