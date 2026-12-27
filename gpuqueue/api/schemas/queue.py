"""Schemas for the queue endpoint."""

from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field

from gpuqueue.api.schemas.jobs import JobSummary
from gpuqueue.core import QueuedJob, QueueState
from gpuqueue.core.resource_manager import BlockReason, RejectionCode
from gpuqueue.domain import Job, Reservation


class AssignedJobResponse(BaseModel):
    """One job on one GPU. A job that uses several GPUs appears once for each."""

    job: JobSummary
    gpu_uuid: str
    reserved_memory_mb: int | None
    """Null if the job did not say what it needs. It then has the GPU to itself."""
    exclusive: bool

    @classmethod
    def build(cls, job: Job, reservation: Reservation) -> Self:
        return cls(
            job=JobSummary.build(job),
            gpu_uuid=reservation.gpu_uuid,
            reserved_memory_mb=reservation.reserved_memory_mb,
            exclusive=reservation.exclusive,
        )


class RejectionResponse(BaseModel):
    """Why one GPU is unsuitable now."""

    model_config = ConfigDict(from_attributes=True)

    gpu: str
    """A UUID, or `index N` if the job asked for an index that does not exist."""
    code: RejectionCode
    required_mb: int | None = None
    available_mb: int | None = None
    """What could be promised to a new job, after reservations and the safety margin."""
    usable_mb: int | None = None


class QueuedJobResponse(BaseModel):
    job: JobSummary
    required_memory_mb: int | None
    """Per GPU."""
    gpu_count: int
    exclusive: bool
    """Whether it needs a GPU to itself, by request or because its need is unknown."""
    priority_raised_by: float
    """Levels added because it has waited."""
    reason: BlockReason | None
    """Null if it can start now."""
    details: dict[str, Any] = Field(description="The figures or names behind some of the reasons.")
    gpus: list[RejectionResponse]

    @classmethod
    def build(cls, item: QueuedJob) -> Self:
        request = item.job.spec.resources
        return cls(
            job=JobSummary.build(item.job),
            required_memory_mb=request.vram_mb,
            gpu_count=request.gpu_count,
            exclusive=request.requires_whole_gpu,
            priority_raised_by=item.raised_by,
            reason=item.decision.reason,
            details=item.decision.details,
            gpus=[
                RejectionResponse(gpu=found.gpu, code=found.code, **found.details)
                for found in item.decision.rejections
            ],
        )


class HoldResponse(BaseModel):
    """GPUs on which nothing new starts until one waiting job has them."""

    model_config = ConfigDict(from_attributes=True)

    job_id: str
    gpu_uuids: list[str]


class QueueResponse(BaseModel):
    assigned: list[AssignedJobResponse]
    """Jobs that hold a GPU, including those starting or being stopped."""
    waiting: list[QueuedJobResponse]
    """In the order in which they are considered. The policy decides what a job that
    does not fit means for those behind it."""
    waiting_total: int
    retrying: list[JobSummary]
    """Jobs that failed and will be queued again at `retry_at`."""
    paused: list[JobSummary]
    """Jobs that hold nothing until someone resumes them."""
    hold: HoldResponse | None

    @classmethod
    def build(cls, state: QueueState) -> Self:
        return cls(
            assigned=[AssignedJobResponse.build(*item) for item in state.assigned],
            waiting=[QueuedJobResponse.build(item) for item in state.waiting],
            waiting_total=state.waiting_total,
            retrying=[JobSummary.build(job) for job in state.retrying],
            paused=[JobSummary.build(job) for job in state.paused],
            hold=HoldResponse.model_validate(state.hold) if state.hold else None,
        )
