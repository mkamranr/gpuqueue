"""Endpoints for managing workers."""

from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query, status

from gpuqueue.api.auth import Audit, require_admin, require_viewer
from gpuqueue.api.dependencies import WorkerHubDependency, WorkerManagerDependency
from gpuqueue.api.schemas.common import DENIED, ErrorResponse
from gpuqueue.api.schemas.workers import (
    WorkerCreate,
    WorkerListResponse,
    WorkerResponse,
    WorkerTokenResponse,
)

router = APIRouter(
    prefix="/workers",
    tags=["workers"],
    dependencies=[Depends(require_viewer)],
    responses=DENIED,
)

_ADMIN: Final = [Depends(require_admin)]
_BAD_REQUEST: Final[dict[int | str, dict[str, Any]]] = {400: {"model": ErrorResponse}}
_NOT_FOUND: Final[dict[int | str, dict[str, Any]]] = {404: {"model": ErrorResponse}}
_CONFLICT: Final[dict[int | str, dict[str, Any]]] = {409: {"model": ErrorResponse}}


@router.get("")
def list_workers(workers: WorkerManagerDependency, hub: WorkerHubDependency) -> WorkerListResponse:
    """List the machines that run jobs for this daemon. Its own is not among them."""
    fleet = hub.fleet()
    return WorkerListResponse(items=[WorkerResponse.build(item, fleet) for item in workers.list()])


@router.post(
    "", dependencies=_ADMIN, status_code=status.HTTP_201_CREATED, responses=_BAD_REQUEST | _CONFLICT
)
def add_worker(
    request: WorkerCreate,
    workers: WorkerManagerDependency,
    hub: WorkerHubDependency,
    audit: Audit,
) -> WorkerTokenResponse:
    """Register a worker and return its token.

    Give the token to `gpuqueue worker join` on the other machine. It is not stored here, so it
    cannot be shown again.
    """
    item, token = workers.add(request.name)
    audit("worker.add", request.name)
    return WorkerTokenResponse(worker=WorkerResponse.build(item, hub.fleet()), token=token)


@router.get("/{name}", responses=_NOT_FOUND)
def get_worker(
    name: str, workers: WorkerManagerDependency, hub: WorkerHubDependency
) -> WorkerResponse:
    return WorkerResponse.build(workers.get(name), hub.fleet())


@router.post("/{name}/enable", dependencies=_ADMIN, responses=_NOT_FOUND)
def enable_worker(
    name: str, workers: WorkerManagerDependency, hub: WorkerHubDependency, audit: Audit
) -> WorkerResponse:
    """Let the scheduler assign jobs to this worker. Repeating the request is harmless."""
    item = workers.set_enabled(name, enabled=True)
    audit("worker.enable", name)
    return WorkerResponse.build(item, hub.fleet())


@router.post("/{name}/disable", dependencies=_ADMIN, responses=_NOT_FOUND)
def disable_worker(
    name: str, workers: WorkerManagerDependency, hub: WorkerHubDependency, audit: Audit
) -> WorkerResponse:
    """Stop assigning jobs to this worker. Jobs already assigned to it continue."""
    item = workers.set_enabled(name, enabled=False)
    audit("worker.disable", name)
    return WorkerResponse.build(item, hub.fleet())


@router.post("/{name}/token", dependencies=_ADMIN, responses=_NOT_FOUND)
def renew_worker_token(
    name: str, workers: WorkerManagerDependency, hub: WorkerHubDependency, audit: Audit
) -> WorkerTokenResponse:
    """Replace a worker's token, for example because it leaked. The old one stops working now."""
    item, token = workers.renew_token(name)
    audit("worker.renew_token", name)
    return WorkerTokenResponse(worker=WorkerResponse.build(item, hub.fleet()), token=token)


@router.delete(
    "/{name}",
    dependencies=_ADMIN,
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_NOT_FOUND | _CONFLICT,
)
def remove_worker(
    name: str,
    workers: WorkerManagerDependency,
    audit: Audit,
    force: Annotated[
        bool,
        Query(
            description="Also if jobs are assigned to it. They become `INTERRUPTED`, although "
            "their processes may still run. Only use this if you know that they do not."
        ),
    ] = False,
) -> None:
    """Remove a worker. Its token stops working, and its name can be used again."""
    workers.remove(name, force=force)
    audit("worker.remove", name)
