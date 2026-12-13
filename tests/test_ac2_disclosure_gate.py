"""验收②：虚构转写稿前 120 秒没有告知话术时，任务状态为 consent_check_failed。

边界（[0, 120) 左闭右开）、词表可配置、窗口可配置、书面/消息同意不需要检测，
都在这里钉住。
"""
from __future__ import annotations

import uuid

from app.models import SaiMinutes, SaiRecordingTask
from support import (boundary_segments, disclosure_segments, late_disclosure_segments,
                     register, segment, silent_segments, upload)


def _task_of(response) -> dict:
    body = response.json()
    assert body.get("task") is not None, body
    return body["task"]


def test_no_keyword_in_first_120s_suspends_the_task(client, session):
    visit_id = uuid.uuid4()
    assert register(client, visit_id, consent_method="verbal_recorded").status_code == 201

    response = upload(client, visit_id, silent_segments())
    assert response.status_code == 201
    task = _task_of(response)
    assert task["status"] == "consent_check_failed"
    assert task["failure_reason"] == "DISCLOSURE_NOT_FOUND"
    assert task["check_required"] is True
    assert task["check_window_seconds"] == 120
    assert task["keyword_hits"] == []
    assert task["resolved_at"] is None
    assert response.json()["minutes_id"] is None
    assert response.json()["recording"]["status"] == "consent_check_failed"

    # 挂起的任务不能有纪要，也不能进复核队列
    assert session.query(SaiMinutes).count() == 0
    assert client.get("/api/sai/review-queue").json()["total"] == 0


def test_keyword_at_12s_passes_and_records_the_hit(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201

    response = upload(client, visit_id, disclosure_segments(at_ms=12_000))
    task = _task_of(response)
    assert task["status"] == "minutes_ready"
    assert task["resolution"] == "disclosure_found"
    assert task["failure_reason"] is None
    assert task["keyword_hits"], "命中详情不能为空，复核要看具体哪句话"
    hit = task["keyword_hits"][0]
    assert hit["at_ms"] >= 12_000
    assert hit["keyword"] in ("录音", "记录", "同意", "纪要")
    assert response.json()["minutes_id"]

    queue = client.get("/api/sai/review-queue").json()
    assert queue["total"] == 1
    assert queue["items"][0]["status"] == "pending_review"


def test_keyword_only_after_the_window_still_fails(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201

    task = _task_of(upload(client, visit_id, late_disclosure_segments()))
    assert task["status"] == "consent_check_failed"
    assert task["failure_reason"] == "DISCLOSURE_NOT_FOUND"


def test_segment_starting_exactly_at_120s_is_outside_the_window(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201

    task = _task_of(upload(client, visit_id, boundary_segments(120_000)))
    assert task["status"] == "consent_check_failed"


def test_segment_starting_just_inside_the_window_is_scanned(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201

    task = _task_of(upload(client, visit_id, boundary_segments(119_000)))
    assert task["status"] == "minutes_ready"


def test_transcript_without_disclosure_and_empty_segments_fails(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201

    task = _task_of(upload(client, visit_id, []))
    assert task["status"] == "consent_check_failed"
    assert task["check_window_seconds"] == 120


def test_keyword_list_comes_from_the_environment(client, monkeypatch):
    monkeypatch.setenv("SAI_DISCLOSURE_KEYWORDS", "本次沟通我会录音")
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201

    # 默认词表里的「记录」不在这次的自定义词表里，所以仍然挂起
    custom_miss = [segment(5_000, "我们会做记录并整理纪要，您看可以吗？")]
    task = _task_of(upload(client, visit_id, custom_miss))
    assert task["status"] == "consent_check_failed"

    custom_hit = [segment(5_000, "先说明一下，本次沟通我会录音，用于整理纪要。")]
    task = _task_of(upload(client, visit_id, custom_hit))
    assert task["status"] == "minutes_ready"
    assert task["keyword_hits"][0]["keyword"] == "本次沟通我会录音"


def test_org_level_window_and_keywords_override_the_environment(client, admin_client):
    updated = admin_client.put("/api/sai/consent-config",
                               json={"window_seconds": 5, "keywords": ["保密"]})
    assert updated.status_code == 200
    assert updated.json()["source"] == "org"

    config = client.get("/api/sai/consent-config").json()
    assert config == {"window_seconds": 5, "keywords": ["保密"], "source": "org"}

    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201

    # 第 30 秒才说「保密」——组织把窗口收紧到 5 秒后算超窗
    late = [segment(0, "王经理您好。"), segment(30_000, "这条信息请保密。")]
    assert _task_of(upload(client, visit_id, late))["status"] == "consent_check_failed"

    # 第 2 秒说「保密」——在窗口内
    early = [segment(2_000, "这条信息请保密，我们内部使用。")]
    task = _task_of(upload(client, visit_id, early))
    assert task["status"] == "minutes_ready"
    assert task["check_window_seconds"] == 5


def test_org_config_is_isolated_between_orgs(client, admin_client, other_org_client):
    assert admin_client.put("/api/sai/consent-config",
                            json={"window_seconds": 5, "keywords": ["保密"]}).status_code == 200
    other = other_org_client.get("/api/sai/consent-config").json()
    assert other["source"] == "env"
    assert other["window_seconds"] == 120


def test_written_consent_skips_the_disclosure_check(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id, consent_method="written",
                    evidence_file_id=str(uuid.uuid4())).status_code == 201

    response = upload(client, visit_id, silent_segments())
    task = _task_of(response)
    assert task["status"] == "minutes_ready"
    assert task["check_required"] is False
    assert task["resolution"] == "non_verbal_consent"
    assert response.json()["minutes_id"]


def test_message_consent_skips_the_disclosure_check(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id, consent_method="message").status_code == 201

    task = _task_of(upload(client, visit_id, silent_segments()))
    assert task["status"] == "minutes_ready"
    assert task["check_required"] is False


def test_suspended_task_can_be_inspected_through_the_task_endpoint(client):
    visit_id = uuid.uuid4()
    assert register(client, visit_id).status_code == 201
    body = upload(client, visit_id, silent_segments()).json()
    task_id = body["task"]["id"]

    fetched = client.get(f"/api/sai/recording-tasks/{task_id}")
    assert fetched.status_code == 200
    assert fetched.json()["task"]["status"] == "consent_check_failed"

    listed = client.get(f"/api/sai/visits/{visit_id}/recording-tasks").json()
    assert [item["id"] for item in listed["items"]] == [task_id]
