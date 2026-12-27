"""What the daemon returns. Fields added by newer daemons are ignored."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict


class JobStatus(StrEnum):
    QUEUED = "QUEUED"
    WAITING = "WAITING"
    SCHEDULED = "SCHEDULED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    CANCELLING = "CANCELLING"
    RETRY_WAIT = "RETRY_WAIT"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    INTERRUPTED = "INTERRUPTED"

    @property
    def is_terminal(self) -> bool:
        """Whether the job is over, unless it is retried by hand."""
        return self in _TERMINAL


_TERMINAL = frozenset(
    {
        JobStatus.COMPLETED,
        JobStatus.FAILED,
        JobStatus.CANCELLED,
        JobStatus.TIMED_OUT,
        JobStatus.INTERRUPTED,
    }
)


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class Pagination(_Model):
    total: int
    """How many there are overall."""
    limit: int
    offset: int


class JobReceipt(_Model):
    """Confirms that a request about a job was accepted. Use ``get_job`` for its details."""

    id: str
    status: JobStatus
    created_at: datetime


class Attempt(_Model):
    """One execution of a job."""

    id: str
    attempt_number: int
    status: JobStatus
    gpu_uuid: str | None
    pid: int | None
    exit_code: int | None
    """Negative means killed by that signal."""
    termination_reason: str | None
    error_message: str | None
    started_at: datetime | None
    finished_at: datetime | None


class Resources(_Model):
    gpu: str | int | list[int | str]
    vram_gb: float | None
    cpu_cores: int | None
    system_ram_gb: float | None
    exclusive: bool


class Execution(_Model):
    timeout_seconds: int | None
    retries: int
    termination_grace_seconds: float | None


class JobSummary(_Model):
    id: str
    name: str | None
    status: JobStatus
    priority: str
    progress_percent: float | None
    progress_message: str | None
    progress_updated_at: datetime | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    retry_at: datetime | None = None
    """When a job in ``RETRY_WAIT`` is queued again."""


class Job(JobSummary):
    command: list[str]
    working_dir: str | None
    resources: Resources
    execution: Execution
    environment_variables: list[str]
    """Names only; the daemon does not return the values."""
    metadata: dict[str, Any]
    result: dict[str, Any] | None
    latest_attempt: Attempt | None


class JobPage(_Model):
    items: list[JobSummary]
    pagination: Pagination


class JobEvent(_Model):
    sequence: int
    """Position within the job, starting at 1."""
    event_type: str
    attempt_id: str | None
    payload: dict[str, Any]
    created_at: datetime


class EventPage(_Model):
    items: list[JobEvent]
    pagination: Pagination


class LogChunk(_Model):
    attempt: int
    """The attempt number, or 0 if the job has not been scheduled yet."""
    stream: str
    text: str
    offset: int
    """Where ``text`` starts. Later than requested if older output has been dropped."""
    next_offset: int
    """Pass as ``offset`` to continue reading."""
    end_offset: int
    """Bytes of output produced so far."""


class GPUMetrics(_Model):
    """``None`` means that the device does not report the value."""

    used_memory_mb: int | None
    free_memory_mb: int | None
    gpu_utilization_percent: int | None
    memory_utilization_percent: int | None
    temperature_celsius: int | None
    power_watts: float | None


class GPUTelemetry(_Model):
    status: str
    """``ok``, ``stale`` (the metrics may be wrong), or ``unavailable``."""
    detail: str | None
    sampled_at: datetime | None
    metrics: GPUMetrics | None


class GPUReservations(_Model):
    """What GPUQueue's own jobs declared, not measured use."""

    count: int
    declared_memory_mb: int
    exclusive: bool


class GPU(_Model):
    uuid: str
    index: int
    name: str
    total_memory_mb: int
    enabled: bool
    last_seen_at: datetime
    reservations: GPUReservations
    telemetry: GPUTelemetry


class AssignedJob(_Model):
    job: JobSummary
    gpu_uuid: str
    reserved_memory_mb: int | None
    """``None`` if the job did not say what it needs. It then has the GPU to itself."""
    exclusive: bool


class Rejection(_Model):
    """Why one GPU is unsuitable now."""

    gpu: str
    code: str
    required_mb: int | None
    available_mb: int | None
    usable_mb: int | None


class QueuedJob(_Model):
    job: JobSummary
    required_memory_mb: int | None
    exclusive: bool
    priority_raised_by: float
    reason: str | None
    """``None`` if it can start now."""
    gpus: list[Rejection]


class Queue(_Model):
    assigned: list[AssignedJob]
    waiting: list[QueuedJob]
    """In the order in which they are considered."""
    waiting_total: int
    retrying: list[JobSummary]


class ComponentHealth(_Model):
    status: str
    detail: str | None


class HealthComponents(_Model):
    database: ComponentHealth
    gpu_backend: ComponentHealth


class Health(_Model):
    status: str
    """Health of the daemon itself. A GPU backend problem does not change it."""
    version: str
    components: HealthComponents


class Version(_Model):
    version: str
    api_version: str


class JobLimits(_Model):
    max_retries: int
    default_timeout_seconds: int
    default_termination_grace_seconds: float
    max_log_size_mb: int
    allow_unbounded_jobs: bool
    gpu_safety_margin_gb: float


class SystemInfo(_Model):
    version: str
    python_version: str
    platform: str
    cpu_count: int | None
    gpu_driver_version: str | None
    started_at: datetime
    uptime_seconds: float
    job_limits: JobLimits


class Durations(_Model):
    count: int
    mean_seconds: float | None
    max_seconds: float | None
    last_seconds: float | None


class SchedulerMetrics(_Model):
    cycles: Durations
    failed_cycles: int
    delays: Durations


class ExecutionMetrics(_Model):
    durations: Durations
    finished_attempts: dict[str, int]


class ReservationMetrics(_Model):
    count: int
    declared_memory_mb: int
    exclusive_count: int


class RecoveryMetrics(_Model):
    interrupted_attempts: int
    surviving_attempts: int


class SystemMetrics(_Model):
    since: datetime
    jobs_by_status: dict[str, int]
    active_attempts: int
    scheduler: SchedulerMetrics
    execution: ExecutionMetrics
    reservations: ReservationMetrics
    recovery: RecoveryMetrics
    gpus: list[GPU]
