"""Schemas for the queue endpoint."""

from typing import Self

from pydantic import BaseModel, ConfigDict

from gpuqueue.api.schemas.jobs import JobSummary
from gpuqueue.core import QueuedJob, QueueState
from gpuqueue.core.resource_manager import BlockReason, RejectionCode
from gpuqueue.domain import Job, Reservation


class AssignedJobResponse(BaseModel):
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
    exclusive: bool
    """Whether it needs a GPU to itself, by request or because its need is unknown."""
    priority_raised_by: float
    """Levels added because it has waited."""
    reason: BlockReason | None
    """Null if it can start now."""
    gpus: list[RejectionResponse]

    @classmethod
    def build(cls, item: QueuedJob) -> Self:
        request = item.job.spec.resources
        return cls(
            job=JobSummary.build(item.job),
            required_memory_mb=request.vram_mb,
            exclusive=request.requires_whole_gpu,
            priority_raised_by=item.raised_by,
            reason=item.decision.reason,
            gpus=[
                RejectionResponse(gpu=found.gpu, code=found.code, **found.details)
                for found in item.decision.rejections
            ],
        )


class QueueResponse(BaseModel):
    assigned: list[AssignedJobResponse]
    """Jobs that hold a GPU, including those starting or being stopped."""
    waiting: list[QueuedJobResponse]
    """In the order in which they are considered. A job that does not fit is passed over."""
    waiting_total: int
    retrying: list[JobSummary]
    """Jobs that failed and will be queued again at `retry_at`."""

    @classmethod
    def build(cls, state: QueueState) -> Self:
        return cls(
            assigned=[AssignedJobResponse.build(*item) for item in state.assigned],
            waiting=[QueuedJobResponse.build(item) for item in state.waiting],
            waiting_total=state.waiting_total,
            retrying=[JobSummary.build(job) for job in state.retrying],
        )
