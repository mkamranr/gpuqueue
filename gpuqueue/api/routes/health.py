"""Health endpoint."""

from typing import Final

from fastapi import APIRouter, Response, status

from gpuqueue import __version__
from gpuqueue.api.dependencies import ComponentsDependency, DatabaseDependency, TelemetryDependency
from gpuqueue.api.schemas.system import (
    ComponentHealth,
    HealthComponents,
    HealthResponse,
    HealthStatus,
)
from gpuqueue.exceptions import DatabaseError
from gpuqueue.logging import get_logger
from gpuqueue.telemetry import Freshness, TelemetryState

router = APIRouter(tags=["system"])

_log = get_logger("api")

MAX_SCHEDULER_SILENCE_SECONDS: Final = 60


@router.get("/health", responses={503: {"model": HealthResponse}})
def health(
    components: ComponentsDependency,
    database: DatabaseDependency,
    telemetry: TelemetryDependency,
    response: Response,
) -> HealthResponse:
    """Report whether the daemon can do its work.

    A problem with the GPU backend is reported, but does not change the overall status.
    """
    database_health = ComponentHealth(status=HealthStatus.OK)
    try:
        database.check()
    except DatabaseError as exc:
        _log.error("health.database_check_failed", error_code=exc.code, error=exc.message)
        database_health = ComponentHealth(
            status=HealthStatus.ERROR, detail="The database check failed; see the daemon log."
        )
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    scheduler_health = _scheduler_health(components)
    if scheduler_health.status is HealthStatus.ERROR:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    failing = response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(
        status=HealthStatus.ERROR if failing else HealthStatus.OK,
        version=__version__,
        components=HealthComponents(
            database=database_health,
            gpu_backend=_gpu_backend_health(
                telemetry.state(), uses_gpus=components.settings.gpu.backend != "none"
            ),
            scheduler=scheduler_health,
        ),
    )


def _scheduler_health(components: ComponentsDependency) -> ComponentHealth:
    silence = components.metrics.scheduler_silence()
    if silence is None:
        return ComponentHealth(status=HealthStatus.UNKNOWN, detail="It has not been started.")
    interval = components.settings.scheduler.interval_ms / 1000
    if silence > max(MAX_SCHEDULER_SILENCE_SECONDS, 3 * interval):
        return ComponentHealth(
            status=HealthStatus.ERROR,
            detail=f"No cycle was completed for {silence:.0f} seconds; see the daemon log.",
        )
    return ComponentHealth(status=HealthStatus.OK)


def _gpu_backend_health(state: TelemetryState, *, uses_gpus: bool) -> ComponentHealth:
    snapshot = state.snapshot
    if snapshot is None:
        return ComponentHealth(status=HealthStatus.UNKNOWN, detail="No telemetry collected yet.")
    if state.freshness is not Freshness.FRESH:
        return ComponentHealth(
            status=HealthStatus.ERROR,
            detail=f"Telemetry is stale; the last sample was at {snapshot.sampled_at.isoformat()}.",
        )
    if snapshot.backend_error is not None:
        return ComponentHealth(status=HealthStatus.ERROR, detail=snapshot.backend_error)
    problems = [*snapshot.problems, *(item.error for item in snapshot.devices if item.error)]
    if not uses_gpus:
        return ComponentHealth(
            status=HealthStatus.OK, detail="This machine's own GPUs are not used."
        )
    if not snapshot.devices and not problems:
        problems = ["No GPUs were found."]
    if problems:
        return ComponentHealth(status=HealthStatus.DEGRADED, detail=" ".join(problems))
    return ComponentHealth(status=HealthStatus.OK)
