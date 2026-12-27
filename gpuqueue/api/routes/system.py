"""Version, information, and metrics endpoints."""

import os
import platform
from datetime import UTC, datetime

from fastapi import APIRouter, Depends

from gpuqueue import __version__
from gpuqueue.api.auth import require_api_key
from gpuqueue.api.dependencies import (
    ComponentsDependency,
    GPUManagerDependency,
    JobManagerDependency,
    TelemetryDependency,
)
from gpuqueue.api.schemas.common import ErrorResponse
from gpuqueue.api.schemas.gpus import GPUResponse
from gpuqueue.api.schemas.system import (
    DurationResponse,
    ExecutionMetrics,
    JobLimits,
    RecoveryMetrics,
    ReservationMetrics,
    SchedulerMetrics,
    SystemInfoResponse,
    SystemMetricsResponse,
    VersionResponse,
)

router = APIRouter(
    tags=["system"],
    dependencies=[Depends(require_api_key)],
    responses={401: {"model": ErrorResponse}},
)


@router.get("/version")
def get_version() -> VersionResponse:
    return VersionResponse(version=__version__)


@router.get("/system/info")
def get_system_info(
    components: ComponentsDependency, telemetry: TelemetryDependency
) -> SystemInfoResponse:
    """Describe the daemon, its machine, and the limits it applies to jobs."""
    settings = components.settings
    started_at = components.metrics.snapshot().started_at
    snapshot = telemetry.state().snapshot
    return SystemInfoResponse(
        version=__version__,
        python_version=platform.python_version(),
        platform=platform.platform(),
        cpu_count=os.cpu_count(),
        gpu_driver_version=snapshot.driver_version if snapshot else None,
        started_at=started_at,
        uptime_seconds=max((datetime.now(UTC) - started_at).total_seconds(), 0),
        job_limits=JobLimits(
            max_retries=settings.execution.max_retries,
            default_timeout_seconds=settings.execution.default_timeout_seconds,
            default_termination_grace_seconds=settings.execution.termination_grace_seconds,
            max_log_size_mb=settings.execution.max_log_size_mb,
            allow_unbounded_jobs=settings.gpu.allow_unbounded_jobs,
            gpu_safety_margin_gb=settings.gpu.safety_margin_gb,
        ),
    )


@router.get("/system/metrics")
def get_system_metrics(
    components: ComponentsDependency,
    jobs: JobManagerDependency,
    gpus: GPUManagerDependency,
    telemetry: TelemetryDependency,
) -> SystemMetricsResponse:
    """Return current totals, and measurements since the daemon started."""
    runtime = components.metrics.snapshot()
    state = telemetry.state()
    details = gpus.list()
    held = [reservation for detail in details for reservation in detail.reservations]
    return SystemMetricsResponse(
        since=runtime.started_at,
        jobs_by_status=jobs.count_by_status(),
        active_attempts=components.active_attempts(),
        scheduler=SchedulerMetrics(
            cycles=DurationResponse.build(runtime.scheduler_cycles),
            failed_cycles=runtime.scheduler_failed_cycles,
            delays=DurationResponse.build(runtime.scheduling_delays),
        ),
        execution=ExecutionMetrics(
            durations=DurationResponse.build(runtime.execution_durations),
            finished_attempts=dict(runtime.finished_attempts),
        ),
        reservations=ReservationMetrics(
            count=len(held),
            declared_memory_mb=sum(item.reserved_memory_mb or 0 for item in held),
            exclusive_count=sum(item.exclusive for item in held),
        ),
        recovery=RecoveryMetrics(
            interrupted_attempts=runtime.recovered_attempts,
            surviving_attempts=runtime.surviving_attempts,
        ),
        gpus=[GPUResponse.build(detail, state) for detail in details],
    )
