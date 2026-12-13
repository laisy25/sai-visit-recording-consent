"""Seed helpers shared by the test modules.

Every value is fictional: counterpart roles are 行政主管/采购负责人, never a person's
name; identifiers are random UUIDs; statements are placeholder compliance wording.
No customer name, no real person, no real company.
"""
from __future__ import annotations

import uuid

import sqlalchemy as sa

from app.models import SaiStatementVersion, new_uuid, utcnow

ORG_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
ORG_B = uuid.UUID("22222222-2222-4222-8222-222222222222")
SITE_A = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
SITE_B = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
ACTOR = uuid.UUID("33333333-3333-4333-8333-333333333333")
ADMIN = uuid.UUID("55555555-5555-4555-8555-555555555555")

STATEMENT_TEXT = ("我已告知对方：本次沟通将录音，录音仅用于整理拜访纪要与内部复盘；"
                  "对方表示同意。本声明为虚构测试文本。")

DISCLOSURE_TEXT = ("王经理您好，先跟您说明一下：本次沟通我会录音，仅用于整理拜访纪要，"
                   "不会外传，您看可以吗？")
NO_KEYWORD_TEXT = "王经理您好，今天想跟您聊聊园区今年的招商计划和交付节奏。"


def auth_headers(org: uuid.UUID = ORG_A, actor: uuid.UUID = ACTOR,
                 site: uuid.UUID = SITE_A, roles: str = "sai_sales") -> dict[str, str]:
    return {"X-Actor-Id": str(actor), "X-Org-Id": str(org),
            "X-Site-Id": str(site), "X-Roles": roles}


def seed_statement(session, *, org_id: uuid.UUID = ORG_A, site_id: uuid.UUID = SITE_A,
                   version: str = "v1", text: str = STATEMENT_TEXT,
                   active: bool = True) -> SaiStatementVersion:
    if active:
        for row in session.scalars(sa.select(SaiStatementVersion).where(
                SaiStatementVersion.org_id == org_id,
                SaiStatementVersion.is_active.is_(True),
                SaiStatementVersion.deleted_at.is_(None))).all():
            row.is_active = False
    row = SaiStatementVersion(
        id=new_uuid(), org_id=org_id, site_id=site_id, version=version,
        statement_text=text, is_active=active, effective_at=utcnow(),
        published_by=ADMIN, created_by=ADMIN, created_at=utcnow(), updated_at=utcnow())
    session.add(row)
    session.flush()
    return row


def segment(start_ms: int, text: str, duration_ms: int = 6000) -> dict:
    return {"start_ms": start_ms, "end_ms": start_ms + duration_ms, "text": text}


def disclosure_segments(at_ms: int = 12_000) -> list[dict]:
    """录音开头就说了告知话术（默认第 12 秒）。"""
    return [
        segment(0, "王经理您好，感谢您抽时间。"),
        segment(at_ms, DISCLOSURE_TEXT),
        segment(at_ms + 6_000, "我们这边今年重点做产业资源对接。"),
    ]


def silent_segments() -> list[dict]:
    """通篇没有告知话术：开头 120 秒内只有寒暄与业务内容。"""
    return [
        segment(0, "王经理您好，感谢您抽时间。"),
        segment(20_000, NO_KEYWORD_TEXT),
        segment(60_000, "我们这边今年重点做产业资源对接，想听听您的想法。"),
        segment(150_000, "那今天就先聊到这里，后续我把资料发您。"),
    ]


def late_disclosure_segments() -> list[dict]:
    """告知话术在第 5 分钟才出现——超出前 120 秒窗口。"""
    return [
        segment(0, "王经理您好，感谢您抽时间。"),
        segment(30_000, NO_KEYWORD_TEXT),
        segment(300_000, DISCLOSURE_TEXT),
    ]


def boundary_segments(start_ms: int) -> list[dict]:
    """把告知话术放在窗口边界上，用来钉住 [0, window) 的开闭区间。"""
    return [segment(0, "王经理您好。"), segment(start_ms, DISCLOSURE_TEXT)]


def register(client, visit_id: uuid.UUID, **overrides):
    body = {
        "consent_method": "verbal_recorded",
        "acknowledged": True,
        "counterpart_role": "园区行政主管",
        "statement_version": "v1",
    }
    body.update(overrides)
    return client.post(f"/api/sai/visits/{visit_id}/recording-consent", json=body)


def upload(client, visit_id: uuid.UUID, segments=None, **overrides):
    body = {
        "original_filename": "visit-2027-0218.m4a",
        "duration_seconds": 900,
        "size_bytes": 4_718_592,
        "content_type": "audio/m4a",
        "transcript_segments": silent_segments() if segments is None else segments,
    }
    body.update(overrides)
    return client.post(f"/api/sai/visits/{visit_id}/recordings", json=body)
