"""Append-only job events."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any


class EventType(StrEnum):
    JOB_SUBMITTED = "job.submitted"
    JOB_QUEUED = "job.queued"
    JOB_WAITING = "job.waiting"
    JOB_SCHEDULED = "job.scheduled"
    JOB_STARTING = "job.starting"
    JOB_STARTED = "job.started"
    JOB_PROGRESS_UPDATED = "job.progress_updated"
    JOB_PAUSE_REQUESTED = "job.pause_requested"
    JOB_PAUSE_WITHDRAWN = "job.pause_withdrawn"
    JOB_PAUSED = "job.paused"
    JOB_CANCELLATION_REQUESTED = "job.cancellation_requested"
    JOB_CANCELLED = "job.cancelled"
    JOB_COMPLETED = "job.completed"
    JOB_FAILED = "job.failed"
    JOB_TIMED_OUT = "job.timed_out"
    JOB_INTERRUPTED = "job.interrupted"
    JOB_RETRY_SCHEDULED = "job.retry_scheduled"
    RESOURCE_RESERVED = "resource.reserved"
    RESOURCE_RELEASED = "resource.released"
    SCHEDULER_NO_ELIGIBLE_GPU = "scheduler.no_eligible_gpu"
    SCHEDULER_JOB_BYPASSED = "scheduler.job_bypassed"
    SCHEDULER_GPUS_KEPT_FREE = "scheduler.gpus_kept_free"


@dataclass(frozen=True, slots=True)
class JobEvent:
    id: str
    job_id: str
    attempt_id: str | None
    sequence: int
    """Position within the job, starting at 1. Orders events that share a timestamp."""
    event_type: EventType
    payload: dict[str, Any]
    created_at: datetime
