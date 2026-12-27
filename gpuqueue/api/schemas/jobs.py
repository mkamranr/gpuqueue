"""Schemas for job endpoints. The submission body is ``domain.JobSpec``."""

from datetime import datetime
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gpuqueue.api.schemas.common import Pagination
from gpuqueue.constants import MAX_PROGRESS_MESSAGE_LENGTH
from gpuqueue.core import JobDetail
from gpuqueue.database import Page
from gpuqueue.domain import (
    AttemptStatus,
    EventType,
    ExecutionPolicy,
    Job,
    JobEvent,
    JobStatus,
    LogStream,
    ResourceRequest,
)


class JobStatusResponse(BaseModel):
    """Returned when a request about a job is accepted."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    status: JobStatus
    created_at: datetime


class JobSummary(BaseModel):
    id: str
    name: str | None
    group: str | None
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
    retry_at: datetime | None
    """When a job in `RETRY_WAIT` is queued again."""
    submitted_by: str | None
    """The name of the API key. Null for jobs from before version 1.0."""

    @classmethod
    def build(cls, job: Job) -> Self:
        return cls(**_summary_fields(job))


class JobListResponse(BaseModel):
    items: list[JobSummary]
    pagination: Pagination

    @classmethod
    def build(cls, page: Page[Job]) -> Self:
        return cls(
            items=[JobSummary.build(job) for job in page.items],
            pagination=Pagination(total=page.total, limit=page.limit, offset=page.offset),
        )


class AttemptResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    attempt_number: int
    status: AttemptStatus
    gpu_uuid: str | None
    """The first of `gpu_uuids`."""
    gpu_uuids: list[str]
    pid: int | None
    exit_code: int | None
    termination_reason: str | None
    error_message: str | None
    started_at: datetime | None
    finished_at: datetime | None
    worker: str | None
    """The worker that runs it, or null for the daemon's own machine."""


class JobResponse(JobSummary):
    command: list[str]
    working_dir: str | None
    resources: ResourceRequest
    execution: ExecutionPolicy
    environment_variables: list[str]
    """Names only: values often hold credentials."""
    metadata: dict[str, Any]
    result: dict[str, Any] | None
    latest_attempt: AttemptResponse | None
    peak_memory_mb: int | None
    """The most that the latest attempt was seen using on any one GPU, if that can be measured."""

    @classmethod
    def build_detail(cls, detail: JobDetail) -> Self:
        job, attempt = detail.job, detail.latest_attempt
        return cls(
            **_summary_fields(job),
            command=list(job.spec.command),
            working_dir=job.spec.working_dir,
            resources=job.spec.resources,
            execution=job.spec.execution,
            environment_variables=sorted(job.spec.environment),
            metadata=job.spec.metadata,
            result=job.result,
            latest_attempt=AttemptResponse.model_validate(attempt) if attempt else None,
            peak_memory_mb=detail.peak_memory_mb,
        )


class EventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sequence: int
    """Position within the job, starting at 1."""
    event_type: EventType
    attempt_id: str | None
    payload: dict[str, Any]
    created_at: datetime


class EventListResponse(BaseModel):
    items: list[EventResponse]
    pagination: Pagination

    @classmethod
    def build(cls, page: Page[JobEvent]) -> Self:
        return cls(
            items=[EventResponse.model_validate(event) for event in page.items],
            pagination=Pagination(total=page.total, limit=page.limit, offset=page.offset),
        )


class ProgressUpdate(BaseModel):
    """A field that is left out keeps its value; null clears it."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    progress_percent: float | None = Field(default=None, ge=0, le=100)
    progress_message: str | None = Field(default=None, max_length=MAX_PROGRESS_MESSAGE_LENGTH)

    @model_validator(mode="after")
    def _check_not_empty(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("at least one field is required")
        return self


class ProgressResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    progress_percent: float | None
    progress_message: str | None
    progress_updated_at: datetime


class AttemptRequestsResponse(BaseModel):
    """What is asked of a running job."""

    pause_requested: bool


class MemoryEstimateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    runs: int
    """How many completed, measured runs it is based on."""
    highest_peak_mb: int | None
    vram_gb: float | None
    """What to declare per GPU, with some headroom. Null if there are too few runs to say."""


class LogResponse(BaseModel):
    attempt: int
    """The attempt number, or 0 if the job has not been scheduled yet."""
    stream: LogStream
    text: str
    offset: int
    """Where `text` starts. Later than requested if older output has been dropped."""
    next_offset: int
    """Pass as `offset` to continue reading."""
    end_offset: int
    """Bytes of output produced so far."""


def _summary_fields(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "name": job.spec.name,
        "group": job.spec.group,
        "status": job.status,
        "priority": job.spec.priority.label,
        "progress_percent": job.progress_percent,
        "progress_message": job.progress_message,
        "progress_updated_at": job.progress_updated_at,
        "error_message": job.error_message,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "retry_at": job.retry_at,
        "submitted_by": job.submitted_by,
    }
