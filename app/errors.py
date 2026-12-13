"""Domain errors -> the JSON envelope the platform's clients already parse.

Every failure carries a stable machine code (``CONSENT_REQUIRED``,
``DISCLOSURE_NOT_FOUND`` ...) next to the HTTP status, because the mini-program
and the sales workbench branch on the code, not on the HTTP status alone.
"""
from __future__ import annotations

from typing import Any


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra

    def body(self) -> dict[str, Any]:
        detail: dict[str, Any] = {"code": self.code, "message": self.message}
        detail.update(self.extra)
        return {"detail": detail}


# ---- stable reason codes ---------------------------------------------------
CONSENT_REQUIRED = "CONSENT_REQUIRED"
CONSENT_NOT_FOUND = "CONSENT_NOT_FOUND"
CONSENT_ACK_REQUIRED = "CONSENT_ACK_REQUIRED"
STATEMENT_VERSION_UNKNOWN = "STATEMENT_VERSION_UNKNOWN"
STATEMENT_VERSION_INACTIVE = "STATEMENT_VERSION_INACTIVE"
EVIDENCE_NOT_FOUND = "EVIDENCE_NOT_FOUND"
DISCLOSURE_NOT_FOUND = "DISCLOSURE_NOT_FOUND"
PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
INVALID_STATE = "INVALID_STATE"
FORBIDDEN_ROLE = "FORBIDDEN_ROLE"
UNAUTHENTICATED = "UNAUTHENTICATED"
BAD_IDENTITY = "BAD_IDENTITY"
NOT_FOUND = "NOT_FOUND"
