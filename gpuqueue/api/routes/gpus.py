"""GPU endpoints."""

from typing import Any, Final

from fastapi import APIRouter, Depends

from gpuqueue.api.auth import require_api_key
from gpuqueue.api.dependencies import GPUManagerDependency, TelemetryDependency
from gpuqueue.api.schemas.common import ErrorResponse
from gpuqueue.api.schemas.gpus import GPUListResponse, GPUResponse

router = APIRouter(
    prefix="/gpus",
    tags=["gpus"],
    dependencies=[Depends(require_api_key)],
    responses={401: {"model": ErrorResponse}},
)

_NOT_FOUND: Final[dict[int | str, dict[str, Any]]] = {404: {"model": ErrorResponse}}


@router.get("")
def list_gpus(gpus: GPUManagerDependency, telemetry: TelemetryDependency) -> GPUListResponse:
    """List every GPU ever detected, including those that are no longer present."""
    state = telemetry.state()
    return GPUListResponse(items=[GPUResponse.build(item, state) for item in gpus.list()])


@router.get("/{gpu_uuid}", responses=_NOT_FOUND)
def get_gpu(
    gpu_uuid: str, gpus: GPUManagerDependency, telemetry: TelemetryDependency
) -> GPUResponse:
    return GPUResponse.build(gpus.get(gpu_uuid), telemetry.state())


@router.post("/{gpu_uuid}/enable", responses=_NOT_FOUND)
def enable_gpu(
    gpu_uuid: str, gpus: GPUManagerDependency, telemetry: TelemetryDependency
) -> GPUResponse:
    """Let the scheduler assign jobs to this GPU. Repeating the request is harmless."""
    return GPUResponse.build(gpus.set_enabled(gpu_uuid, enabled=True), telemetry.state())


@router.post("/{gpu_uuid}/disable", responses=_NOT_FOUND)
def disable_gpu(
    gpu_uuid: str, gpus: GPUManagerDependency, telemetry: TelemetryDependency
) -> GPUResponse:
    """Stop assigning jobs to this GPU. Jobs already assigned to it continue.

    The choice survives restarts. Repeating the request is harmless.
    """
    return GPUResponse.build(gpus.set_enabled(gpu_uuid, enabled=False), telemetry.state())
