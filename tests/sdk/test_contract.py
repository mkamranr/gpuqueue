"""The client's models and the server's schemas are written separately; keep them the same."""

from enum import StrEnum

import pytest
from pydantic import BaseModel

from gpuqueue.api.schemas import access, common, gpus, jobs, queue, system, workers
from gpuqueue.domain import JobStatus, ResourceRequest, WorkerCapabilities
from gpuqueue.domain.jobs import ExecutionPolicy
from gpuqueue.sdk import models
from gpuqueue.sdk.client import _GPUList, _KeyList, _WorkerList

PAIRS: list[tuple[type[BaseModel], type[BaseModel]]] = [
    (models.Pagination, common.Pagination),
    (models.JobReceipt, jobs.JobStatusResponse),
    (models.Attempt, jobs.AttemptResponse),
    (models.Resources, ResourceRequest),
    (models.Execution, ExecutionPolicy),
    (models.JobSummary, jobs.JobSummary),
    (models.Job, jobs.JobResponse),
    (models.JobPage, jobs.JobListResponse),
    (models.JobEvent, jobs.EventResponse),
    (models.EventPage, jobs.EventListResponse),
    (models.LogChunk, jobs.LogResponse),
    (models.GPUMetrics, gpus.GPUMetricsResponse),
    (models.GPUTelemetry, gpus.GPUTelemetryResponse),
    (models.GPUReservations, gpus.GPUReservationsResponse),
    (models.GPU, gpus.GPUResponse),
    (_GPUList, gpus.GPUListResponse),
    (models.AssignedJob, queue.AssignedJobResponse),
    (models.Rejection, queue.RejectionResponse),
    (models.QueuedJob, queue.QueuedJobResponse),
    (models.Queue, queue.QueueResponse),
    (models.Hold, queue.HoldResponse),
    (models.MemoryEstimate, jobs.MemoryEstimateResponse),
    (models.ComponentHealth, system.ComponentHealth),
    (models.HealthComponents, system.HealthComponents),
    (models.Health, system.HealthResponse),
    (models.Version, system.VersionResponse),
    (models.JobLimits, system.JobLimits),
    (models.SystemInfo, system.SystemInfoResponse),
    (models.Identity, access.IdentityResponse),
    (models.Key, access.KeyResponse),
    (_KeyList, access.KeyListResponse),
    (models.KeySecret, access.KeySecretResponse),
    (models.AuditRecord, access.AuditRecordResponse),
    (models.AuditPage, access.AuditResponse),
    (_WorkerList, workers.WorkerListResponse),
    (models.Worker, workers.WorkerResponse),
    (models.WorkerToken, workers.WorkerTokenResponse),
    (models.WorkerCapabilities, WorkerCapabilities),
    (models.Durations, system.DurationResponse),
    (models.SchedulerMetrics, system.SchedulerMetrics),
    (models.ExecutionMetrics, system.ExecutionMetrics),
    (models.ReservationMetrics, system.ReservationMetrics),
    (models.RecoveryMetrics, system.RecoveryMetrics),
    (models.SystemMetrics, system.SystemMetricsResponse),
]


def nullable(model: type[BaseModel]) -> dict[str, bool]:
    """Return whether each field may be null."""
    return {
        name: type(None) in getattr(field.annotation, "__args__", ())
        for name, field in model.model_fields.items()
    }


@pytest.mark.parametrize(("client", "server"), PAIRS, ids=lambda model: model.__name__)
def test_fields_match(client: type[BaseModel], server: type[BaseModel]) -> None:
    assert nullable(client) == nullable(server)


def test_every_client_model_is_compared() -> None:
    defined = {
        item
        for item in vars(models).values()
        if isinstance(item, type)
        and issubclass(item, BaseModel)
        and item.__module__ == models.__name__
        and not item.__name__.startswith("_")
    }
    assert defined <= {client for client, _ in PAIRS}


def test_statuses_match() -> None:
    def describe(enum: type[StrEnum]) -> dict[str, bool]:
        return {member.value: member.is_terminal for member in enum}  # type: ignore[attr-defined]

    assert describe(models.JobStatus) == describe(JobStatus)
