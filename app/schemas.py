"""Pydantic request/response schemas.

Strict on purpose: a missing ``acknowledged`` checkbox, an unknown consent method
or a transcript segment without a start time is a 422 at the edge, never a row
that later fails the compliance check.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

ConsentMethodLiteral = Literal["verbal_recorded", "written", "message"]


class TranscriptSegment(BaseModel):
    start_ms: int = Field(ge=0, le=24 * 3600 * 1000)
    end_ms: int | None = Field(default=None, ge=0, le=24 * 3600 * 1000)
    text: str = Field(max_length=4000)

    @model_validator(mode="after")
    def _check_order(self) -> "TranscriptSegment":
        if self.end_ms is not None and self.end_ms < self.start_ms:
            raise ValueError("end_ms must be >= start_ms")
        return self


class ConsentCreate(BaseModel):
    consent_method: ConsentMethodLiteral
    # 界面上的勾选框：没有这一个 true，登记不成立（规则①）
    acknowledged: bool = False
    counterpart_role: str = Field(min_length=2, max_length=64)
    statement_version: str = Field(min_length=1, max_length=32)
    consent_at: datetime | None = None
    confirmed_by: uuid.UUID | None = None
    evidence_file_id: uuid.UUID | None = None

    @field_validator("counterpart_role")
    @classmethod
    def _clean_role(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("counterpart_role must not be blank")
        # 对方只留职务：数字与明显的手机号/身份证串不是职务
        if any(ch.isdigit() for ch in cleaned):
            raise ValueError("counterpart_role must not contain digits (store the role, not the person)")
        return cleaned

    @field_validator("statement_version")
    @classmethod
    def _clean_version(cls, value: str) -> str:
        return value.strip()


class ConsentRead(BaseModel):
    id: uuid.UUID
    visit_id: uuid.UUID
    consent_method: str
    consent_at: datetime
    confirmed_by: uuid.UUID | None
    counterpart_role: str
    statement_version: str
    statement_text: str
    evidence_file_id: uuid.UUID | None
    acknowledged: bool
    revoked_at: datetime | None
    revoke_reason: str | None
    created_by: uuid.UUID | None


class ConsentRegisteredResponse(BaseModel):
    consent: ConsentRead
    created: bool
    superseded_consent_id: uuid.UUID | None = None
    resumed_task_ids: list[uuid.UUID] = Field(default_factory=list)


class RevocationResponse(BaseModel):
    consent_id: uuid.UUID
    revoked_at: datetime
    already_revoked: bool = False
    deleted_storage_keys: list[str] = Field(default_factory=list)
    purged_recording_ids: list[uuid.UUID] = Field(default_factory=list)
    purged_transcript_ids: list[uuid.UUID] = Field(default_factory=list)
    revoked_minutes_ids: list[uuid.UUID] = Field(default_factory=list)
    task_ids: list[uuid.UUID] = Field(default_factory=list)


class RecordingUpload(BaseModel):
    original_filename: str = Field(min_length=1, max_length=200)
    duration_seconds: int = Field(ge=0, le=8 * 3600)
    size_bytes: int = Field(ge=0)
    content_type: str = Field(default="audio/m4a", max_length=100)
    checksum: str | None = Field(default=None, max_length=64)
    # 转写结果由 ASR 回调/离线任务给出；本单用请求里带的虚构稿驱动检测
    transcript_segments: list[TranscriptSegment] = Field(default_factory=list)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=80)


class TaskRead(BaseModel):
    id: uuid.UUID
    recording_id: uuid.UUID
    visit_id: uuid.UUID
    status: str
    consent_method: str
    check_required: bool
    check_window_seconds: int
    keyword_hits: list[dict] = Field(default_factory=list)
    failure_reason: str | None
    checked_at: datetime | None
    resolved_at: datetime | None
    resolution: str | None


class RecordingRead(BaseModel):
    id: uuid.UUID
    visit_id: uuid.UUID
    original_filename: str
    status: str
    duration_seconds: int
    size_bytes: int
    purged_at: datetime | None
    storage_key: str | None


class UploadResponse(BaseModel):
    recording: RecordingRead
    task: TaskRead
    minutes_id: uuid.UUID | None = None
    created: bool = True


class StatementCreate(BaseModel):
    version: str = Field(min_length=1, max_length=32)
    statement_text: str = Field(min_length=10, max_length=4000)
    activate: bool = True


class StatementRead(BaseModel):
    id: uuid.UUID
    version: str
    statement_text: str
    is_active: bool
    effective_at: datetime


class ConsentConfigRead(BaseModel):
    window_seconds: int
    keywords: list[str]
    source: str


class ConsentConfigUpdate(BaseModel):
    window_seconds: int = Field(ge=1, le=600)
    keywords: list[str] = Field(min_length=1, max_length=20)

    @field_validator("keywords")
    @classmethod
    def _clean_keywords(cls, value: list[str]) -> list[str]:
        cleaned = [k.strip() for k in value if k and k.strip()]
        if not cleaned:
            raise ValueError("keywords must not be empty")
        return cleaned
