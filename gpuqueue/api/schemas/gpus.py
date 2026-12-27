"""Schemas for GPU endpoints."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict

from gpuqueue.core import GPUDetail
from gpuqueue.telemetry import Freshness, HistorySample, TelemetryState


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
    worker: str | None
    """The worker that has it, or null for the daemon's own machine."""
    index: int
    """Last observed index in its machine. It can change; use the UUID as the identity."""
    name: str
    total_memory_mb: int
    enabled: bool
    """Whether new jobs may be assigned to it."""
    last_seen_at: datetime
    reservations: GPUReservationsResponse
    telemetry: GPUTelemetryResponse

    @classmethod
    def build(cls, detail: GPUDetail, state: TelemetryState) -> Self:
        """``state`` is that of the whole fleet."""
        device, held = detail.device, detail.reservations
        return cls(
            uuid=device.uuid,
            worker=device.worker,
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
            telemetry=GPUTelemetryResponse.build(device.uuid, state.of(device.worker)),
        )


class GPUListResponse(BaseModel):
    items: list[GPUResponse]


class GPUHistorySample(BaseModel):
    """Null means the value was not reported, or that the GPU could not be read."""

    model_config = ConfigDict(from_attributes=True)

    sampled_at: datetime
    used_memory_mb: int | None = None
    gpu_utilization_percent: int | None = None
    temperature_celsius: int | None = None
    power_watts: float | None = None


class GPUHistory(BaseModel):
    uuid: str
    samples: list[GPUHistorySample]
    """Oldest first."""


class GPUHistoryResponse(BaseModel):
    sample_interval_seconds: float
    """The usual distance between samples. A longer one means that none were taken."""
    items: list[GPUHistory]

    @classmethod
    def build(
        cls, samples: Mapping[str, Sequence[HistorySample]], *, interval_seconds: float
    ) -> Self:
        """``samples`` are those of the GPU's machine, by the GPU's UUID."""

        def convert(uuid: str, sample: HistorySample) -> GPUHistorySample:
            metrics = sample.metrics.get(uuid)
            if metrics is None:
                return GPUHistorySample(sampled_at=sample.sampled_at)
            return GPUHistorySample(
                sampled_at=sample.sampled_at,
                used_memory_mb=metrics.used_memory_mb,
                gpu_utilization_percent=metrics.gpu_utilization_percent,
                temperature_celsius=metrics.temperature_celsius,
                power_watts=metrics.power_watts,
            )

        return cls(
            sample_interval_seconds=interval_seconds,
            items=[
                GPUHistory(uuid=uuid, samples=[convert(uuid, sample) for sample in items])
                for uuid, items in samples.items()
            ],
        )
