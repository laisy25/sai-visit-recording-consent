"""Runtime configuration - every value comes from the process environment.

No ``.env`` file is read: the customer's secret manager injects environment
variables, and this work order forbids baking configuration into the artifact.
The disclosure keyword list and the 120-second window are *configurable* by two
independent routes (see README): process environment as the deployment default,
and a per-organisation row in ``sai_consent_config`` written by an administrator
through ``PUT /api/sai/consent-config``.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

DEFAULT_KEYWORDS: tuple[str, ...] = (
    "录音",      # 本次沟通将录音
    "记录",      # 会做记录 / 记为纪要
    "同意",      # 您是否同意
    "告知",      # 已告知对方
    "纪要",      # 用于整理纪要
    "留存",      # 录音留存
    "转写",      # 语音转写
)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:  # fail fast: a silent wrong window disables the guard
        raise ValueError(f"environment variable {name} must be an integer, got {raw!r}") from exc


def _env_list(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    items = tuple(part.strip() for part in raw.split(",") if part.strip())
    return items or default


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv(
        "DATABASE_URL", "sqlite+pysqlite:///./sai-consent.db"))
    # 生产由 alembic upgrade head 建表；裸检出一条命令可跑时用 SAI_AUTO_CREATE=1
    auto_create: bool = field(default_factory=lambda: os.getenv("SAI_AUTO_CREATE", "1") == "1")
    # 告知话术词表：部署默认值，可被 sai_consent_config 的 org 级覆盖替换
    disclosure_keywords: tuple[str, ...] = field(
        default_factory=lambda: _env_list("SAI_DISCLOSURE_KEYWORDS", DEFAULT_KEYWORDS))
    # 只检查开头这么多个秒；需求写死 120，可配置但默认 120
    disclosure_window_seconds: int = field(
        default_factory=lambda: _env_int("SAI_DISCLOSURE_WINDOW_SECONDS", 120))
    # 能登记/撤回同意、上传录音的角色（S2-IAM 桩）
    operational_roles: tuple[str, ...] = field(
        default_factory=lambda: _env_list("SAI_OPERATIONAL_ROLES", ("sai_sales", "sai_manager")))
    # 维护同意声明文本、改词表的角色
    admin_roles: tuple[str, ...] = field(
        default_factory=lambda: _env_list("SAI_ADMIN_ROLES", ("consent_admin",)))
    # 录音大小上限（字节），超过直接 413，避免把对象存储当上传缓冲区
    max_upload_bytes: int = field(default_factory=lambda: _env_int("SAI_MAX_UPLOAD_BYTES", 200 * 1024 * 1024))


def get_settings() -> Settings:
    settings = Settings()
    if settings.disclosure_window_seconds <= 0:
        raise ValueError("SAI_DISCLOSURE_WINDOW_SECONDS must be > 0")
    if not settings.disclosure_keywords:
        raise ValueError("SAI_DISCLOSURE_KEYWORDS must contain at least one keyword")
    if not settings.operational_roles:
        raise ValueError("SAI_OPERATIONAL_ROLES must contain at least one role")
    return settings
