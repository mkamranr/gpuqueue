"""Admission control: may this job start now, and on which GPU?

Everything here is a pure function of its inputs. See docs/scheduler.md for the reasoning.
"""

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from gpuqueue.config import GPUConfig
from gpuqueue.domain import Reservation, ResourceRequest
from gpuqueue.domain.resources import MB_PER_GB
from gpuqueue.telemetry import DeviceSnapshot, Freshness, HardwareSnapshot, TelemetryState


class BlockReason(StrEnum):
    """Why nothing could be considered at all."""

    TELEMETRY_UNAVAILABLE = "TELEMETRY_UNAVAILABLE"
    TELEMETRY_STALE = "TELEMETRY_STALE"
    GPU_BACKEND_UNAVAILABLE = "GPU_BACKEND_UNAVAILABLE"
    UNBOUNDED_JOBS_DISABLED = "UNBOUNDED_JOBS_DISABLED"
    NO_ELIGIBLE_GPU = "NO_ELIGIBLE_GPU"
    """Individual GPUs were considered; see the rejections."""


class RejectionCode(StrEnum):
    """Why one GPU was unsuitable."""

    NOT_DETECTED = "NOT_DETECTED"
    DISABLED = "DISABLED"
    UNREADABLE = "UNREADABLE"
    EXCLUSIVELY_RESERVED = "EXCLUSIVELY_RESERVED"
    IN_USE = "IN_USE"
    """The job needs the GPU to itself, but another job holds a reservation."""
    EXCEEDS_CAPACITY = "EXCEEDS_CAPACITY"
    """The job could not fit even if the GPU were idle."""
    INSUFFICIENT_MEMORY = "INSUFFICIENT_MEMORY"


@dataclass(frozen=True, slots=True)
class Rejection:
    gpu: str
    """The GPU's UUID, or ``index N`` if no such GPU is detected."""
    code: RejectionCode
    details: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Decision:
    """The chosen GPU, or an explanation of why there is none."""

    gpu_uuid: str | None = None
    reason: BlockReason | None = None
    rejections: tuple[Rejection, ...] = ()

    @property
    def signature(self) -> tuple[object, ...]:
        """Identifies the explanation while ignoring figures that change with every sample."""
        return self.reason, tuple((item.gpu, item.code) for item in self.rejections)

    def explain(self) -> dict[str, Any]:
        """Describe a refusal for the event log."""
        return {
            "reason": self.reason,
            "gpus": [
                {"gpu": item.gpu, "code": item.code, **item.details} for item in self.rejections
            ],
        }


@dataclass(frozen=True, slots=True)
class _Candidate:
    snapshot: DeviceSnapshot
    spare_mb: int
    reservations: int

    def preference(self) -> tuple[object, ...]:
        """Lowest wins: an unshared GPU, then the tightest fit, then the least busy."""
        metrics = self.snapshot.metrics
        utilization = metrics.gpu_utilization_percent if metrics else None
        return (
            self.reservations,
            self.spare_mb,
            # Unknown must not look idle.
            100 if utilization is None else utilization,
            self.snapshot.device.index,
            self.snapshot.device.uuid,
        )


class ResourceManager:
    def __init__(self, config: GPUConfig) -> None:
        self._allow_unbounded = config.allow_unbounded_jobs
        self._margin_mb = math.ceil(config.safety_margin_gb * MB_PER_GB)
        self._unbounded_min_free_mb = math.ceil(config.unbounded_min_free_gb * MB_PER_GB)

    def decide(
        self,
        request: ResourceRequest,
        *,
        telemetry: TelemetryState,
        enabled: Mapping[str, bool],
        held: Collection[Reservation],
    ) -> Decision:
        """Choose a GPU for ``request``.

        ``enabled`` covers every recorded device; ``held`` is every unreleased reservation.
        """
        snapshot = telemetry.snapshot
        if snapshot is None:
            return Decision(reason=BlockReason.TELEMETRY_UNAVAILABLE)
        if telemetry.freshness is not Freshness.FRESH:
            return Decision(reason=BlockReason.TELEMETRY_STALE)
        if snapshot.backend_error is not None:
            return Decision(reason=BlockReason.GPU_BACKEND_UNAVAILABLE)
        if request.vram_mb is None and not self._allow_unbounded:
            # Accepted under an earlier configuration.
            return Decision(reason=BlockReason.UNBOUNDED_JOBS_DISABLED)

        devices, rejections = _select_devices(request, snapshot)
        candidates: list[_Candidate] = []
        for device in devices:
            result = self._evaluate(
                request,
                device,
                enabled=enabled.get(device.device.uuid),
                held=[item for item in held if item.gpu_uuid == device.device.uuid],
                sampled_at=snapshot.sampled_at,
            )
            if isinstance(result, Rejection):
                rejections.append(result)
            else:
                candidates.append(result)
        if not candidates:
            return Decision(reason=BlockReason.NO_ELIGIBLE_GPU, rejections=tuple(rejections))
        best = min(candidates, key=_Candidate.preference)
        return Decision(gpu_uuid=best.snapshot.device.uuid)

    def _evaluate(
        self,
        request: ResourceRequest,
        snapshot: DeviceSnapshot,
        *,
        enabled: bool | None,
        held: Sequence[Reservation],
        sampled_at: datetime,
    ) -> _Candidate | Rejection:
        uuid, total_mb = snapshot.device.uuid, snapshot.device.total_memory_mb
        if enabled is None:
            # Seen by telemetry but not recorded yet, so it cannot be reserved.
            return Rejection(uuid, RejectionCode.NOT_DETECTED)
        if not enabled:
            return Rejection(uuid, RejectionCode.DISABLED)
        if snapshot.metrics is None or snapshot.metrics.free_memory_mb is None:
            return Rejection(uuid, RejectionCode.UNREADABLE)
        if any(item.exclusive for item in held):
            return Rejection(uuid, RejectionCode.EXCLUSIVELY_RESERVED)
        if held and request.requires_whole_gpu:
            return Rejection(uuid, RejectionCode.IN_USE)

        needed_mb = self._unbounded_min_free_mb if request.vram_mb is None else request.vram_mb
        if needed_mb > total_mb - self._margin_mb:
            return Rejection(
                uuid,
                RejectionCode.EXCEEDS_CAPACITY,
                {"required_mb": needed_mb, "usable_mb": max(total_mb - self._margin_mb, 0)},
            )
        available_mb = self._available_mb(
            total_mb=total_mb,
            free_mb=snapshot.metrics.free_memory_mb,
            held=held,
            sampled_at=sampled_at,
        )
        if needed_mb > available_mb:
            return Rejection(
                uuid,
                RejectionCode.INSUFFICIENT_MEMORY,
                {"required_mb": needed_mb, "available_mb": max(available_mb, 0)},
            )
        return _Candidate(snapshot, available_mb - needed_mb, len(held))

    def _available_mb(
        self, *, total_mb: int, free_mb: int, held: Sequence[Reservation], sampled_at: datetime
    ) -> int:
        """Return the memory that may still be promised: the lower of two independent limits.

        Measured: free memory, less reservations the sample cannot reflect because their process
        was not yet confirmed running. Other reservations are already visible as used memory, so
        subtracting them here would count them twice.

        Promised: total memory, less every reservation. This uses no measurement. It stops a
        process that has not yet allocated what it declared from having that memory given away.
        """
        # A held reservation of unknown size is always exclusive, so it was handled earlier.
        unrealized = sum(
            item.reserved_memory_mb or 0
            for item in held
            if item.activated_at is None or item.activated_at >= sampled_at
        )
        promised = sum(item.reserved_memory_mb or 0 for item in held)
        return min(free_mb - unrealized, total_mb - promised) - self._margin_mb


def _select_devices(
    request: ResourceRequest, snapshot: HardwareSnapshot
) -> tuple[list[DeviceSnapshot], list[Rejection]]:
    """Resolve the requested selector against the devices present right now."""
    if request.gpu == "auto":
        return list(snapshot.devices), []
    selectors = request.gpu if isinstance(request.gpu, tuple) else (request.gpu,)
    by_index = {item.device.index: item for item in snapshot.devices}
    chosen: dict[str, DeviceSnapshot] = {}
    missing: list[Rejection] = []
    for selector in selectors:
        found = by_index.get(selector) if isinstance(selector, int) else snapshot.get(selector)
        if found is None:
            label = f"index {selector}" if isinstance(selector, int) else selector
            missing.append(Rejection(label, RejectionCode.NOT_DETECTED))
        else:
            chosen[found.device.uuid] = found
    return list(chosen.values()), missing
