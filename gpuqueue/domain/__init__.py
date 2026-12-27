"""Domain model: pure types and rules with no database, HTTP, or hardware dependencies."""

from gpuqueue.domain.devices import GPUDevice
from gpuqueue.domain.enums import (
    AttemptStatus,
    JobPriority,
    JobStatus,
    LogStream,
    ReservationStatus,
)
from gpuqueue.domain.events import EventType, JobEvent
from gpuqueue.domain.jobs import ExecutionPolicy, Job, JobAttempt, JobLog, JobSpec
from gpuqueue.domain.resources import Reservation, ResourceRequest

__all__ = [
    "AttemptStatus",
    "EventType",
    "ExecutionPolicy",
    "GPUDevice",
    "Job",
    "JobAttempt",
    "JobEvent",
    "JobLog",
    "JobPriority",
    "JobSpec",
    "JobStatus",
    "LogStream",
    "Reservation",
    "ReservationStatus",
    "ResourceRequest",
]
