"""Schemas for system endpoints."""

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import BaseModel

from gpuqueue.api.schemas.gpus import GPUResponse
from gpuqueue.domain import AttemptStatus, JobStatus
from gpuqueue.metrics import DurationSummary


class HealthStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    ERROR = "error"
    UNKNOWN = "unknown"


class ComponentHealth(BaseModel):
    status: HealthStatus
    detail: str | None = None


class HealthComponents(BaseModel):
    database: ComponentHealth
    gpu_backend: ComponentHealth


class HealthResponse(BaseModel):
    status: HealthStatus
    """Health of the daemon itself. A GPU backend problem does not change it."""
    version: str
    components: HealthComponents


class VersionResponse(BaseModel):
    version: str
    api_version: str = "v1"


class JobLimits(BaseModel):
    max_retries: int
    default_timeout_seconds: int
    default_termination_grace_seconds: float
    max_log_size_mb: int
    allow_unbounded_jobs: bool
    """Whether jobs may omit `resources.vram_gb`."""
    gpu_safety_margin_gb: float


class SystemInfoResponse(BaseModel):
    version: str
    python_version: str
    platform: str
    cpu_count: int | None
    gpu_driver_version: str | None
    started_at: datetime
    uptime_seconds: float
    job_limits: JobLimits


class DurationResponse(BaseModel):
    count: int
    mean_seconds: float | None
    max_seconds: float | None
    last_seconds: float | None

    @classmethod
    def build(cls, summary: DurationSummary) -> Self:
        measured = summary.count > 0
        return cls(
            count=summary.count,
            mean_seconds=summary.total_seconds / summary.count if measured else None,
            max_seconds=summary.max_seconds if measured else None,
            last_seconds=summary.last_seconds,
        )


class SchedulerMetrics(BaseModel):
    cycles: DurationResponse
    failed_cycles: int
    delays: DurationResponse
    """From submission to assignment of a GPU, for first attempts only."""


class ExecutionMetrics(BaseModel):
    durations: DurationResponse
    finished_attempts: dict[AttemptStatus, int]


class ReservationMetrics(BaseModel):
    count: int
    declared_memory_mb: int
    """Excludes jobs of unknown size, which reserve a whole GPU."""
    exclusive_count: int


class RecoveryMetrics(BaseModel):
    """Attempts that an earlier daemon left unfinished."""

    interrupted_attempts: int
    """How many have been settled because no process was left."""
    surviving_attempts: int
    """How many still have running processes, and so keep their GPU."""


class SystemMetricsResponse(BaseModel):
    since: datetime
    """When the daemon started. Durations, failures, and finished attempts count from here."""
    jobs_by_status: dict[JobStatus, int]
    active_attempts: int
    """Attempts supervised by the daemon now."""
    scheduler: SchedulerMetrics
    execution: ExecutionMetrics
    reservations: ReservationMetrics
    recovery: RecoveryMetrics
    gpus: list[GPUResponse]
