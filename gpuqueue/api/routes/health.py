"""Health endpoint."""

from fastapi import APIRouter, Response, status

from gpuqueue import __version__
from gpuqueue.api.dependencies import DatabaseDependency, TelemetryDependency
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


@router.get("/health", responses={503: {"model": HealthResponse}})
def health(
    database: DatabaseDependency, telemetry: TelemetryDependency, response: Response
) -> HealthResponse:
    """Report daemon health, with the GPU backend reported separately."""
    database_health = ComponentHealth(status=HealthStatus.OK)
    try:
        database.check()
    except DatabaseError as exc:
        _log.error("health.database_check_failed", error_code=exc.code, error=exc.message)
        database_health = ComponentHealth(
            status=HealthStatus.ERROR, detail="The database check failed; see the daemon log."
        )
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(
        status=database_health.status,
        version=__version__,
        components=HealthComponents(
            database=database_health,
            gpu_backend=_gpu_backend_health(telemetry.state()),
        ),
    )


def _gpu_backend_health(state: TelemetryState) -> ComponentHealth:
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
    if not snapshot.devices and not problems:
        problems = ["No GPUs were found."]
    if problems:
        return ComponentHealth(status=HealthStatus.DEGRADED, detail=" ".join(problems))
    return ComponentHealth(status=HealthStatus.OK)
