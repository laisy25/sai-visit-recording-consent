"""验收④：审计日志中能查到同意登记与撤回两条记录。

审计是可复核的事实来源：动作名、资源 id、操作人、detail 里的对象键都在。
"""
from __future__ import annotations

import uuid

from app.models import SaiAuditLog
from support import disclosure_segments, register, upload

REGISTERED = "sai.recording_consent.registered"
REVOKED = "sai.recording_consent.revoked"


def _prepare(client):
    visit_id = uuid.uuid4()
    registered = register(client, visit_id)
    assert registered.status_code == 201
    assert upload(client, visit_id, disclosure_segments()).status_code == 201
    assert client.delete(f"/api/sai/visits/{visit_id}/recording-consent",
                         params={"reason": "对方书面撤回"}).status_code == 200
    return visit_id, registered.json()["consent"]["id"]


def test_registration_and_revocation_are_both_audited(client):
    visit_id, consent_id = _prepare(client)

    events = client.get("/api/sai/audit-events",
                        params={"resource_type": "sai_recording_consent"}).json()
    assert events["total"] == 2
    actions = [item["action"] for item in events["items"]]
    assert set(actions) == {REGISTERED, REVOKED}
    # 两条都指向同一份同意记录
    assert {item["resource_id"] for item in events["items"]} == {consent_id}
    assert all(item["detail"]["visit_id"] == str(visit_id) for item in events["items"])

    registered = next(i for i in events["items"] if i["action"] == REGISTERED)
    revoked = next(i for i in events["items"] if i["action"] == REVOKED)
    assert registered["detail"]["consent_method"] == "verbal_recorded"
    assert registered["detail"]["acknowledged"] is True
    assert registered["detail"]["counterpart_role"] == "园区行政主管"
    assert revoked["detail"]["revoke_reason"] == "对方书面撤回"
    assert len(revoked["detail"]["deleted_storage_keys"]) == 2
    assert len(revoked["detail"]["minutes_ids"]) == 1
    assert revoked["actor_id"] == registered["actor_id"]


def test_audit_action_filter_and_limit(client):
    _prepare(client)
    only_revoked = client.get("/api/sai/audit-events",
                              params={"action": REVOKED}).json()
    assert only_revoked["total"] == 1
    assert only_revoked["items"][0]["action"] == REVOKED

    limited = client.get("/api/sai/audit-events", params={"limit": 1}).json()
    assert limited["total"] == 1

    others = client.get("/api/sai/audit-events",
                        params={"resource_type": "sai_minutes"}).json()
    assert others["total"] >= 1


def test_duplicate_revocation_does_not_write_a_second_audit_row(client, session):
    visit_id, _ = _prepare(client)
    client.delete(f"/api/sai/visits/{visit_id}/recording-consent")
    rows = session.query(SaiAuditLog).filter(SaiAuditLog.action == REVOKED).all()
    assert len(rows) == 1


def test_superseded_registration_is_audited(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id, consent_method="verbal_recorded").status_code == 201
    replaced = register(client, visit_id, consent_method="written",
                        evidence_file_id=str(uuid.uuid4()))
    assert replaced.status_code == 201
    assert replaced.json()["superseded_consent_id"]

    events = client.get("/api/sai/audit-events",
                        params={"resource_type": "sai_recording_consent"}).json()
    actions = [item["action"] for item in events["items"]]
    assert "sai.recording_consent.superseded" in actions
    assert actions.count(REGISTERED) == 2


def test_audit_events_are_org_scoped(client, other_org_client):
    _, consent_id = _prepare(client)
    foreign = other_org_client.get("/api/sai/audit-events",
                                   params={"resource_id": consent_id}).json()
    assert foreign["total"] == 0


def test_audit_table_is_append_only():
    columns = {column.name for column in SaiAuditLog.__table__.columns}
    assert "created_at" in columns
    assert "created_by" in columns
    assert "updated_at" not in columns
    assert "deleted_at" not in columns


def test_admin_statement_publication_is_audited(admin_client):
    created = admin_client.post("/api/sai/statement-versions", json={
        "version": "v9",
        "statement_text": "这是虚构的第九版同意声明文本，用于验证版本发布与审计。",
        "activate": True,
    })
    assert created.status_code == 201

    events = admin_client.get("/api/sai/audit-events",
                              params={"resource_type": "sai_statement_version"}).json()
    assert events["total"] == 1
    assert events["items"][0]["action"] == "sai.statement_version.published"
    assert events["items"][0]["detail"]["version"] == "v9"


def test_audit_cannot_be_deleted_through_the_api(client):
    _prepare(client)
    response = client.delete("/api/sai/audit-events")
    assert response.status_code in (404, 405)
