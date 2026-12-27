"""Domain model: pure types and rules with no database, HTTP, or hardware dependencies."""

from gpuqueue.domain.access import ApiKey, AuditRecord, Principal, Role
from gpuqueue.domain.devices import GPUDevice
from gpuqueue.domain.enums import (
    AttemptStatus,
    JobPriority,
    JobStatus,
    LogStream,
    Placement,
    ReservationStatus,
)
from gpuqueue.domain.events import EventType, JobEvent
from gpuqueue.domain.jobs import ExecutionPolicy, Job, JobAttempt, JobLog, JobSpec
from gpuqueue.domain.resources import Reservation, ResourceRequest
from gpuqueue.domain.workers import ANY_WORKER, LOCAL_WORKER, Worker, WorkerCapabilities

__all__ = [
    "ANY_WORKER",
    "LOCAL_WORKER",
    "ApiKey",
    "AttemptStatus",
    "AuditRecord",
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
    "Placement",
    "Principal",
    "Reservation",
    "ReservationStatus",
    "ResourceRequest",
    "Role",
    "Worker",
    "WorkerCapabilities",
]
