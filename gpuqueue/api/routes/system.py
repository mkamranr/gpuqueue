"""Version, information, and metrics endpoints."""

import os
import platform
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from gpuqueue import __version__
from gpuqueue.api.auth import require_viewer
from gpuqueue.api.dependencies import (
    ComponentsDependency,
    GPUManagerDependency,
    JobManagerDependency,
    TelemetryDependency,
    WorkerHubDependency,
)
from gpuqueue.api.schemas.common import DENIED
from gpuqueue.api.schemas.gpus import GPUResponse
from gpuqueue.api.schemas.system import (
    DurationResponse,
    ExecutionMetrics,
    JobLimits,
    RecoveryMetrics,
    ReservationMetrics,
    SchedulerMetrics,
    StatisticsResponse,
    SystemInfoResponse,
    SystemMetricsResponse,
    VersionResponse,
)

router = APIRouter(
    tags=["system"],
    dependencies=[Depends(require_viewer)],
    responses=DENIED,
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
        default_worker=settings.default_worker,
    )


@router.get("/system/metrics")
def get_system_metrics(
    components: ComponentsDependency,
    jobs: JobManagerDependency,
    gpus: GPUManagerDependency,
    hub: WorkerHubDependency,
) -> SystemMetricsResponse:
    """Return current totals, and measurements since the daemon started."""
    runtime = components.metrics.snapshot()
    state = hub.fleet()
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


@router.get("/system/statistics")
def get_statistics(
    components: ComponentsDependency,
    gpus: GPUManagerDependency,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
    utc_offset_minutes: Annotated[
        int, Query(ge=-840, le=840, description="Decides when a day begins.")
    ] = 0,
) -> StatisticsResponse:
    """Summarise past jobs, from the stored history. Unlike metrics, this survives restarts."""
    statistics = components.statistics.read(
        days=days, utc_offset=timedelta(minutes=utc_offset_minutes)
    )
    return StatisticsResponse.build(statistics, [detail.device.uuid for detail in gpus.list()])
