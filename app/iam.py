"""IAM stub (depends on S2-IAM).

Real deployment: ``get_principal`` calls S2-IAM's introspection endpoint and maps
the returned roles + org/site scope.  This stub trusts the gateway-injected
headers and says so explicitly; every query is still scoped by ``org_id``, so a
wrong header cannot widen the data a caller sees.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Header

from . import errors
from .config import get_settings


@dataclass(frozen=True)
class Principal:
    actor_id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    roles: tuple[str, ...]

    def has_any_role(self, roles: tuple[str, ...]) -> bool:
        return any(r in self.roles for r in roles)


def get_principal(
    x_actor_id: str | None = Header(default=None, alias="X-Actor-Id"),
    x_org_id: str | None = Header(default=None, alias="X-Org-Id"),
    x_site_id: str | None = Header(default=None, alias="X-Site-Id"),
    x_roles: str | None = Header(default=None, alias="X-Roles"),
) -> Principal:
    if not x_actor_id or not x_org_id or not x_site_id:
        raise errors.ApiError(401, errors.UNAUTHENTICATED,
                              "X-Actor-Id / X-Org-Id / X-Site-Id headers are required")
    try:
        actor_id = uuid.UUID(x_actor_id)
        org_id = uuid.UUID(x_org_id)
        site_id = uuid.UUID(x_site_id)
    except ValueError as exc:
        raise errors.ApiError(401, errors.BAD_IDENTITY,
                              "X-Actor-Id / X-Org-Id / X-Site-Id must be UUIDs") from exc
    roles = tuple(r.strip() for r in (x_roles or "").split(",") if r.strip())
    return Principal(actor_id=actor_id, org_id=org_id, site_id=site_id, roles=roles)


def require_operational(principal: Principal) -> None:
    allowed = get_settings().operational_roles
    if not principal.has_any_role(allowed):
        raise errors.ApiError(403, errors.FORBIDDEN_ROLE,
                              f"one of roles {list(allowed)} is required",
                              roles=list(principal.roles))


def require_admin(principal: Principal) -> None:
    allowed = get_settings().admin_roles
    if not principal.has_any_role(allowed):
        raise errors.ApiError(403, errors.FORBIDDEN_ROLE,
                              f"one of roles {list(allowed)} is required",
                              roles=list(principal.roles))


def require_reader(principal: Principal) -> None:
    """Read-only routes are visible to business users *and* the consent admin.

    Writes stay split: only sales/manager can register or upload, only the admin
    can change the declaration text - so an admin cannot silently file a consent
    on behalf of a salesperson.
    """
    settings = get_settings()
    allowed = settings.operational_roles + settings.admin_roles
    if not principal.has_any_role(allowed):
        raise errors.ApiError(403, errors.FORBIDDEN_ROLE,
                              f"one of roles {list(allowed)} is required",
                              roles=list(principal.roles))
