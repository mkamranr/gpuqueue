"""What a worker and the daemon say to each other.

The worker repeats one request, ``sync``, which describes its whole state. The answer says what
should be different. Nothing depends on an answer arriving: if one is lost, the next request shows
that nothing changed, and the daemon says it again. docs/workers.md describes the steps of a job.
"""

from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from gpuqueue.constants import MAX_GPUS_PER_JOB
from gpuqueue.domain import WorkerCapabilities

PROTOCOL_VERSION: Final = 1
"""Raised when an older worker or daemon could misunderstand a newer one."""

MAX_LOG_CHUNK_BYTES: Final = 1024 * 1024

_ID = Annotated[str, StringConstraints(min_length=1, max_length=64)]
_Text = Annotated[str, StringConstraints(max_length=2000)]
_GPU = Annotated[str, StringConstraints(pattern=r"^[\x21-\x7e]{1,96}$")]
_Ago = Annotated[float, Field(ge=0, allow_inf_nan=False)]
"""Seconds before the message was sent. Clocks differ between machines, durations do not."""


class _Message(BaseModel):
    # hide_input_in_errors: a job's environment can contain credentials.
    model_config = ConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)


class GPUReport(_Message):
    uuid: _GPU
    index: int = Field(ge=0)
    name: str = Field(max_length=255)
    total_memory_mb: int = Field(gt=0)
    error: _Text | None = None
    """Why it could not be read. The figures below are then missing."""
    used_memory_mb: int | None = None
    free_memory_mb: int | None = None
    gpu_utilization_percent: int | None = None
    memory_utilization_percent: int | None = None
    temperature_celsius: int | None = None
    power_watts: float | None = None


class TelemetryReport(_Message):
    sampled_ago: _Ago
    gpus: tuple[GPUReport, ...] = Field(max_length=256)
    driver_version: str | None = Field(default=None, max_length=64)
    backend_error: _Text | None = None
    problems: tuple[_Text, ...] = Field(default=(), max_length=256)


class EndReport(_Message):
    status: Literal["COMPLETED", "FAILED", "TIMED_OUT", "INTERRUPTED", "CANCELLED"]
    ago: _Ago
    exit_code: int | None = None
    termination_reason: str | None = Field(default=None, max_length=64)
    error_message: _Text | None = None


class AttemptReport(_Message):
    """An attempt that the worker was told to start, until it is told to forget it."""

    attempt_id: _ID
    pid: int | None = Field(default=None, gt=0)
    process_start_identity: str | None = Field(default=None, max_length=255)
    started_ago: _Ago | None = None
    peak_memory_mb: dict[_GPU, int] = Field(default_factory=dict, max_length=MAX_GPUS_PER_JOB)
    ended: EndReport | None = None
    """Set once its processes are confirmed gone and all of its output has been sent."""


class SyncRequest(_Message):
    protocol: int
    session: _ID
    """New each time the worker starts."""
    sequence: int = Field(ge=1)
    """Counts the requests of a session, so that a delayed one is recognised."""
    machine_id: _ID
    capabilities: WorkerCapabilities
    telemetry: TelemetryReport | None = None
    accepted: tuple[_ID, ...] = Field(default=(), max_length=1000)
    """Attempts that were offered and are ready to start. Nothing has been launched for them."""
    refused: dict[_ID, _Text] = Field(default_factory=dict, max_length=1000)
    """Attempts that cannot be started here, and why. Nothing was launched for them."""
    attempts: tuple[AttemptReport, ...] = Field(default=(), max_length=1000)
    leaving: bool = False
    """The worker is stopping, so nothing more must be offered."""


class Assignment(_Message):
    """An attempt to run."""

    job_id: _ID
    attempt_id: _ID
    gpu_uuids: tuple[_GPU, ...]
    spec: dict[str, Any]
    """A ``domain.JobSpec``, which the worker checks, so that it can refuse a single job."""
    progress_token: str
    pid: int | None = None
    process_start_identity: str | None = None
    started_ago: _Ago | None = None


class SyncResponse(_Message):
    """What the worker should do. Order matters: ``forget`` comes first."""

    forget: tuple[_ID, ...] = ()
    """The daemon has recorded their end, or never wants them started."""
    adopt: tuple[Assignment, ...] = ()
    """Attempts that the worker was told to start but no longer knows. It must find out what became
    of their processes."""
    start: tuple[_ID, ...] = ()
    """Accepted attempts that may be launched now."""
    stop: tuple[_ID, ...] = ()
    offers: tuple[Assignment, ...] = ()


class WorkerIdentity(_Message):
    """Answers a worker that asks whether its token is good."""

    name: str
    version: str
    protocol: int


class LogPosition(_Message):
    next_offset: int
    """How much of the output has arrived."""
