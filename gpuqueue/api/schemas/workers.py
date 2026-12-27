"""Schemas for managing workers."""

from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict

from gpuqueue.domain import WorkerCapabilities
from gpuqueue.telemetry import TelemetryState
from gpuqueue.workers import WorkerDetail, WorkerStatus


class WorkerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    """Letters, digits, dots, hyphens, and underscores."""


class WorkerResponse(BaseModel):
    name: str
    status: WorkerStatus
    enabled: bool
    """Whether new jobs may be assigned to its GPUs."""
    detail: str | None
    """What is wrong with its GPUs, if anything."""
    gpu_count: int
    active_attempts: int
    """Jobs assigned to it, including those that it has yet to start."""
    created_at: datetime
    last_seen_at: datetime | None
    """Up to half a minute old while it is online."""
    gpu_driver_version: str | None
    capabilities: WorkerCapabilities | None
    """Null until it has connected."""

    @classmethod
    def build(cls, item: WorkerDetail, fleet: TelemetryState) -> Self:
        snapshot = fleet.of(item.worker.name).snapshot
        problems: list[str] = []
        if snapshot is not None and item.status is WorkerStatus.ONLINE:
            problems = [
                *([snapshot.backend_error] if snapshot.backend_error else []),
                *snapshot.problems,
                *(device.error for device in snapshot.devices if device.error),
            ]
            if not problems and not snapshot.devices:
                problems = ["No GPUs were found."]
        return cls(
            name=item.worker.name,
            status=item.status,
            enabled=item.worker.enabled,
            detail=" ".join(problems) or None,
            gpu_count=item.gpu_count,
            active_attempts=item.active_attempts,
            created_at=item.worker.created_at,
            last_seen_at=item.worker.last_seen_at,
            gpu_driver_version=snapshot.driver_version if snapshot else None,
            capabilities=item.worker.capabilities,
        )


class WorkerListResponse(BaseModel):
    items: list[WorkerResponse]


class WorkerTokenResponse(BaseModel):
    worker: WorkerResponse
    token: str
    """Shown only now. It lets a machine run this daemon's jobs as this worker."""
