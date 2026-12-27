"""Schemas for API keys and the audit trail."""

from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field

from gpuqueue.api.schemas.common import Pagination
from gpuqueue.database import Page
from gpuqueue.domain import AuditRecord, Role


class IdentityResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    """Of the key: `main` for the one in the daemon's file, `anonymous` without authentication."""
    role: Role


class KeyRenewal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expires_in_days: float | None = Field(default=None, gt=0, le=3650, allow_inf_nan=False)
    """By default it does not expire."""


class KeyCreate(KeyRenewal):
    name: str
    """Letters, digits, dots, hyphens, and underscores."""
    role: Role


class KeyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    role: Role
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    """Up to a minute old."""


class KeyListResponse(BaseModel):
    items: list[KeyResponse]


class KeySecretResponse(BaseModel):
    key: KeyResponse
    secret: str
    """The API key itself. Only returned now."""


class AuditRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    at: datetime
    actor: str
    """The name of the key that was used."""
    role: Role
    """The role that it had."""
    action: str
    """For example `job.submit` or `worker.remove`."""
    target: str | None
    """The ID or name of what was changed."""
    request_id: str | None
    """As in the `X-Request-ID` header of the answer, and in the daemon's log."""


class AuditResponse(BaseModel):
    items: list[AuditRecordResponse]
    pagination: Pagination

    @classmethod
    def build(cls, page: Page[AuditRecord]) -> Self:
        return cls(
            items=[AuditRecordResponse.model_validate(item) for item in page.items],
            pagination=Pagination(total=page.total, limit=page.limit, offset=page.offset),
        )
