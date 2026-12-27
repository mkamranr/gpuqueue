"""GPU endpoints."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query

from gpuqueue.api.auth import Audit, require_admin, require_viewer
from gpuqueue.api.dependencies import (
    ComponentsDependency,
    GPUManagerDependency,
    WorkerHubDependency,
)
from gpuqueue.api.schemas.common import DENIED, ErrorResponse
from gpuqueue.api.schemas.gpus import GPUHistoryResponse, GPUListResponse, GPUResponse
from gpuqueue.telemetry.history import SAMPLE_INTERVAL

router = APIRouter(
    prefix="/gpus",
    tags=["gpus"],
    dependencies=[Depends(require_viewer)],
    responses=DENIED,
)

_ADMIN: Final = [Depends(require_admin)]
_NOT_FOUND: Final[dict[int | str, dict[str, Any]]] = {404: {"model": ErrorResponse}}


@router.get("")
def list_gpus(gpus: GPUManagerDependency, hub: WorkerHubDependency) -> GPUListResponse:
    """List every GPU ever detected, including those that are no longer present."""
    state = hub.fleet()
    return GPUListResponse(items=[GPUResponse.build(item, state) for item in gpus.list()])


@router.get("/history")
def get_gpu_history(
    components: ComponentsDependency,
    minutes: Annotated[int, Query(ge=1, le=60)] = 60,
) -> GPUHistoryResponse:
    """Return recent telemetry of every GPU. At most an hour is kept, and none after a restart."""
    since = datetime.now(UTC) - timedelta(minutes=minutes)
    devices = [detail.device for detail in components.gpus.list()]
    by_machine = {
        worker: components.telemetry.history.since(since)
        if worker is None
        else components.hub.history(worker, since)
        for worker in {device.worker for device in devices}
    }
    return GPUHistoryResponse.build(
        {device.uuid: by_machine[device.worker] for device in devices},
        interval_seconds=max(
            SAMPLE_INTERVAL.total_seconds(), components.settings.gpu.telemetry_interval_seconds
        ),
    )


@router.get("/{gpu_uuid}", responses=_NOT_FOUND)
def get_gpu(gpu_uuid: str, gpus: GPUManagerDependency, hub: WorkerHubDependency) -> GPUResponse:
    return GPUResponse.build(gpus.get(gpu_uuid), hub.fleet())


@router.post("/{gpu_uuid}/enable", dependencies=_ADMIN, responses=_NOT_FOUND)
def enable_gpu(
    gpu_uuid: str, gpus: GPUManagerDependency, hub: WorkerHubDependency, audit: Audit
) -> GPUResponse:
    """Let the scheduler assign jobs to this GPU. Repeating the request is harmless."""
    detail = gpus.set_enabled(gpu_uuid, enabled=True)
    audit("gpu.enable", gpu_uuid)
    return GPUResponse.build(detail, hub.fleet())


@router.post("/{gpu_uuid}/disable", dependencies=_ADMIN, responses=_NOT_FOUND)
def disable_gpu(
    gpu_uuid: str, gpus: GPUManagerDependency, hub: WorkerHubDependency, audit: Audit
) -> GPUResponse:
    """Stop assigning jobs to this GPU. Jobs already assigned to it continue.

    The choice survives restarts. Repeating the request is harmless.
    """
    detail = gpus.set_enabled(gpu_uuid, enabled=False)
    audit("gpu.disable", gpu_uuid)
    return GPUResponse.build(detail, hub.fleet())
