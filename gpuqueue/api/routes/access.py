"""Endpoints for managing API keys and reading the audit trail."""

from datetime import timedelta
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query, status

from gpuqueue.api.auth import Audit, Caller, require_admin
from gpuqueue.api.dependencies import AccessDependency
from gpuqueue.api.schemas.access import (
    AuditResponse,
    IdentityResponse,
    KeyCreate,
    KeyListResponse,
    KeyRenewal,
    KeyResponse,
    KeySecretResponse,
)
from gpuqueue.api.schemas.common import DENIED, ErrorResponse
from gpuqueue.constants import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE

router = APIRouter(tags=["access"], dependencies=[Depends(require_admin)], responses=DENIED)
identity_router = APIRouter(tags=["access"], responses={401: {"model": ErrorResponse}})
"""Separate, because every key may use it."""

_BAD_REQUEST: Final[dict[int | str, dict[str, Any]]] = {400: {"model": ErrorResponse}}
_NOT_FOUND: Final[dict[int | str, dict[str, Any]]] = {404: {"model": ErrorResponse}}
_CONFLICT: Final[dict[int | str, dict[str, Any]]] = {409: {"model": ErrorResponse}}


@identity_router.get("/identity")
def get_identity(caller: Caller) -> IdentityResponse:
    """Say which key this is and what it allows."""
    return IdentityResponse.model_validate(caller)


@router.get("/keys")
def list_keys(access: AccessDependency) -> KeyListResponse:
    """List the named keys. The daemon's main key, which is in a file, is not among them."""
    return KeyListResponse(items=[KeyResponse.model_validate(key) for key in access.list()])


@router.post("/keys", status_code=status.HTTP_201_CREATED, responses=_BAD_REQUEST | _CONFLICT)
def add_key(request: KeyCreate, access: AccessDependency, audit: Audit) -> KeySecretResponse:
    """Create a key. It is not stored here, so it cannot be shown again."""
    key, secret = access.add(
        request.name, request.role, valid_for=_validity(request.expires_in_days)
    )
    audit("key.add", key.name)
    return KeySecretResponse(key=KeyResponse.model_validate(key), secret=secret)


@router.post("/keys/{name}/renew", responses=_NOT_FOUND)
def renew_key(
    name: str, access: AccessDependency, audit: Audit, request: KeyRenewal | None = None
) -> KeySecretResponse:
    """Replace a key, for example because it leaked. The old one stops working now."""
    days = request.expires_in_days if request else None
    key, secret = access.renew(name, valid_for=_validity(days))
    audit("key.renew", name)
    return KeySecretResponse(key=KeyResponse.model_validate(key), secret=secret)


@router.delete("/keys/{name}", status_code=status.HTTP_204_NO_CONTENT, responses=_NOT_FOUND)
def remove_key(name: str, access: AccessDependency, audit: Audit) -> None:
    """Remove a key. It stops working now. Jobs submitted with it are not affected."""
    access.remove(name)
    audit("key.remove", name)


@router.get("/audit")
def list_audit(
    access: AccessDependency,
    actor: Annotated[str | None, Query(description="The name of a key.")] = None,
    action: str | None = None,
    target: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditResponse:
    """List what was changed through the API, and with which key, newest first."""
    return AuditResponse.build(
        access.list_audit(actor=actor, action=action, target=target, limit=limit, offset=offset)
    )


def _validity(days: float | None) -> timedelta | None:
    return None if days is None else timedelta(days=days)
