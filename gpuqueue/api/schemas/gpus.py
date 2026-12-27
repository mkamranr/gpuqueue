"""Schemas for GPU endpoints."""

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict

from gpuqueue.core import GPUDetail
from gpuqueue.telemetry import Freshness, TelemetryState


class TelemetryStatus(StrEnum):
    OK = "ok"
    STALE = "stale"
    """The values are the last ones known and may be wrong."""
    UNAVAILABLE = "unavailable"


class GPUMetricsResponse(BaseModel):
    """Null means the device does not report the value."""

    model_config = ConfigDict(from_attributes=True)

    used_memory_mb: int | None
    free_memory_mb: int | None
    gpu_utilization_percent: int | None
    memory_utilization_percent: int | None
    temperature_celsius: int | None
    power_watts: float | None


class GPUTelemetryResponse(BaseModel):
    status: TelemetryStatus
    detail: str | None = None
    sampled_at: datetime | None = None
    metrics: GPUMetricsResponse | None = None

    @classmethod
    def build(cls, device_uuid: str, state: TelemetryState) -> Self:
        snapshot = state.snapshot
        if snapshot is None:
            return cls(status=TelemetryStatus.UNAVAILABLE, detail="No telemetry collected yet.")
        found = snapshot.get(device_uuid)
        if found is None or found.metrics is None:
            detail = found.error if found else snapshot.backend_error
            return cls(
                status=TelemetryStatus.UNAVAILABLE,
                detail=detail or "The GPU is not currently detected.",
                sampled_at=snapshot.sampled_at,
            )
        return cls(
            status=(
                TelemetryStatus.OK if state.freshness is Freshness.FRESH else TelemetryStatus.STALE
            ),
            sampled_at=snapshot.sampled_at,
            metrics=GPUMetricsResponse.model_validate(found.metrics),
        )


class GPUReservationsResponse(BaseModel):
    """Claims by GPUQueue's own jobs. This is bookkeeping, not measured memory use."""

    count: int
    declared_memory_mb: int
    exclusive: bool
    """Whether one job holds the whole GPU."""


class GPUResponse(BaseModel):
    uuid: str
    index: int
    """Last observed index. It can change; use the UUID as the identity."""
    name: str
    total_memory_mb: int
    enabled: bool
    """Whether new jobs may be assigned to it."""
    last_seen_at: datetime
    reservations: GPUReservationsResponse
    telemetry: GPUTelemetryResponse

    @classmethod
    def build(cls, detail: GPUDetail, state: TelemetryState) -> Self:
        device, held = detail.device, detail.reservations
        return cls(
            uuid=device.uuid,
            index=device.current_index,
            name=device.name,
            total_memory_mb=device.total_memory_mb,
            enabled=device.enabled,
            last_seen_at=device.last_seen_at,
            reservations=GPUReservationsResponse(
                count=len(held),
                declared_memory_mb=sum(item.reserved_memory_mb or 0 for item in held),
                exclusive=any(item.exclusive for item in held),
            ),
            telemetry=GPUTelemetryResponse.build(device.uuid, state),
        )


class GPUListResponse(BaseModel):
    items: list[GPUResponse]
