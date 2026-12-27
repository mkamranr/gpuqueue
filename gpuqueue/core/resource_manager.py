"""Admission control: may this job start now, and on which GPUs?

Everything here is a pure function of its inputs. See docs/scheduler.md for the reasoning.
"""

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from gpuqueue.config import GPUConfig
from gpuqueue.domain import ANY_WORKER, LOCAL_WORKER, Placement, Reservation, ResourceRequest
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
    NOT_ENOUGH_GPUS = "NOT_ENOUGH_GPUS"
    """The same, for a job that needs several at once."""
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    """The job's group already holds as much as it may."""
    BEHIND_ANOTHER_JOB = "BEHIND_ANOTHER_JOB"
    """Under the strict policy, an earlier job must start first."""
    WORKER_UNAVAILABLE = "WORKER_UNAVAILABLE"
    """The machine that the job must run on is not connected, or no longer exists."""
    WORKER_DISABLED = "WORKER_DISABLED"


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
    SAME_GROUP = "SAME_GROUP"
    """The job must not share a GPU with its group, which uses this one."""
    KEPT_FREE = "KEPT_FREE"
    """Nothing new starts here until a job that has waited for long can."""


# The end of a job can remove these.
_TEMPORARY = frozenset(
    {
        RejectionCode.EXCLUSIVELY_RESERVED,
        RejectionCode.IN_USE,
        RejectionCode.INSUFFICIENT_MEMORY,
        RejectionCode.SAME_GROUP,
    }
)


@dataclass(frozen=True, slots=True)
class Rejection:
    gpu: str
    """The GPU's UUID, or ``index N`` if no such GPU is detected."""
    code: RejectionCode
    details: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Decision:
    """The chosen GPUs, or an explanation of why there are none."""

    gpu_uuids: tuple[str, ...] = ()
    reason: BlockReason | None = None
    rejections: tuple[Rejection, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def signature(self) -> tuple[object, ...]:
        """Identifies the explanation while ignoring figures that change with every sample."""
        return (
            self.reason,
            self.details.get("limit"),
            repr(self.details.get("machines")),
            tuple((item.gpu, item.code) for item in self.rejections),
        )

    def explain(self) -> dict[str, Any]:
        """Describe a refusal for the event log."""
        return {
            "reason": self.reason,
            **self.details,
            "gpus": [
                {"gpu": item.gpu, "code": item.code, **item.details} for item in self.rejections
            ],
        }


@dataclass(frozen=True, slots=True)
class _Candidate:
    snapshot: DeviceSnapshot
    spare_mb: int
    reservations: int
    group_preference: int
    """Lowest is best, given the job's placement."""

    def preference(self) -> tuple[object, ...]:
        """Lowest wins: placement, then an unshared GPU, the tightest fit, and the least busy."""
        metrics = self.snapshot.metrics
        utilization = metrics.gpu_utilization_percent if metrics else None
        return (
            self.group_preference,
            self.reservations,
            self.spare_mb,
            # Unknown must not look idle.
            100 if utilization is None else utilization,
            self.snapshot.device.index,
            self.snapshot.device.uuid,
        )


@dataclass(frozen=True, slots=True)
class _Machine:
    name: str | None
    """The worker, or ``None`` for the daemon's own machine."""
    state: TelemetryState
    enabled: bool

    def problem(self) -> BlockReason | None:
        """Why nothing can start on this machine, whatever its GPUs are like."""
        if not self.enabled:
            return BlockReason.WORKER_DISABLED
        snapshot = self.state.snapshot
        if snapshot is None or self.state.freshness is not Freshness.FRESH:
            if self.name is not None:
                return BlockReason.WORKER_UNAVAILABLE
            return (
                BlockReason.TELEMETRY_UNAVAILABLE
                if snapshot is None
                else BlockReason.TELEMETRY_STALE
            )
        if snapshot.backend_error is not None:
            return BlockReason.GPU_BACKEND_UNAVAILABLE
        return None


_ABOUT_GPUS = frozenset({BlockReason.NO_ELIGIBLE_GPU, BlockReason.NOT_ENOUGH_GPUS})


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
        group: str | None = None,
        kept_free: Collection[str] = (),
    ) -> Decision:
        """Choose GPUs for ``request``: all that it needs, or none.

        ``enabled`` covers every recorded device; ``held`` is every unreleased reservation.
        ``group`` is the job's, and ``kept_free`` are GPUs meant for another job.
        """
        if request.vram_mb is None and not self._allow_unbounded:
            # Accepted under an earlier configuration.
            return Decision(reason=BlockReason.UNBOUNDED_JOBS_DISABLED)
        machines = _select_machines(request, telemetry)
        if not machines:
            return Decision(
                reason=BlockReason.WORKER_UNAVAILABLE, details={"worker": request.worker}
            )
        # All of a job's GPUs must be in one machine, so each is judged as a whole.
        results = [
            (
                machine,
                self._decide_on(
                    machine, request, enabled=enabled, held=held, group=group, kept_free=kept_free
                ),
            )
            for machine in machines
        ]
        choices = [result for _, result in results if isinstance(result, list)]
        if choices:
            best = min(choices, key=lambda chosen: [item.preference() for item in chosen])
            # In the machine's order, which programs may take to mean neighbouring devices.
            best.sort(key=lambda item: item.snapshot.device.index)
            return Decision(gpu_uuids=tuple(item.snapshot.device.uuid for item in best))
        return _combine(
            [(machine, item) for machine, item in results if isinstance(item, Decision)]
        )

    def _decide_on(
        self,
        machine: _Machine,
        request: ResourceRequest,
        *,
        enabled: Mapping[str, bool],
        held: Collection[Reservation],
        group: str | None,
        kept_free: Collection[str],
    ) -> list[_Candidate] | Decision:
        """Choose the best GPUs of one machine, best first, or explain why there are too few."""
        if (reason := machine.problem()) is not None:
            details = {} if machine.name is None else {"worker": machine.name}
            return Decision(reason=reason, details=details)
        snapshot = machine.state.snapshot
        assert snapshot is not None  # noqa: S101 - otherwise there is a problem

        candidates, rejections = self._assess(
            request, snapshot, enabled=enabled, held=held, group=group
        )
        for item in [item for item in candidates if item.snapshot.device.uuid in kept_free]:
            candidates.remove(item)
            rejections.append(Rejection(item.snapshot.device.uuid, RejectionCode.KEPT_FREE))
        if len(candidates) < request.gpu_count:
            several = request.gpu_count > 1
            return Decision(
                reason=BlockReason.NOT_ENOUGH_GPUS if several else BlockReason.NO_ELIGIBLE_GPU,
                rejections=tuple(rejections),
                details={"gpus_needed": request.gpu_count, "gpus_suitable": len(candidates)}
                if several
                else {},
            )
        return sorted(candidates, key=_Candidate.preference)[: request.gpu_count]

    def worth_waiting_for(
        self,
        request: ResourceRequest,
        *,
        telemetry: TelemetryState,
        enabled: Mapping[str, bool],
        held: Collection[Reservation],
        group: str | None,
        preferred: Collection[str] = (),
    ) -> tuple[str, ...]:
        """Return the GPUs that ``request`` will most likely get once jobs on them have ended.

        Empty if too few GPUs could ever suit it, or if something else is in the way.
        """
        reserved: dict[str, int] = {}
        for item in held:
            # Unknown means all of it.
            size = 2**40 if item.reserved_memory_mb is None else item.reserved_memory_mb
            reserved[item.gpu_uuid] = reserved.get(item.gpu_uuid, 0) + size
        options: list[list[tuple[bool, bool, int, str]]] = []
        for machine in _select_machines(request, telemetry):
            snapshot = machine.state.snapshot
            if snapshot is None or machine.problem() is not None:
                continue
            free, busy = self._prospects(
                request, snapshot, enabled=enabled, held=held, group=group, reserved=reserved
            )
            ranked = sorted(
                (uuid not in preferred, uuid in busy, reserved.get(uuid, 0), uuid)
                for uuid in free | busy
            )
            if len(ranked) >= request.gpu_count:
                options.append(ranked[: request.gpu_count])
        return tuple(uuid for *_, uuid in min(options)) if options else ()

    def _prospects(
        self,
        request: ResourceRequest,
        snapshot: HardwareSnapshot,
        *,
        enabled: Mapping[str, bool],
        held: Collection[Reservation],
        group: str | None,
        reserved: Mapping[str, int],
    ) -> tuple[set[str], set[str]]:
        """Return the GPUs that suit ``request`` now, and those that will once jobs end."""
        candidates, rejections = self._assess(
            request, snapshot, enabled=enabled, held=held, group=group
        )
        free = {item.snapshot.device.uuid for item in candidates}
        # Memory that other programs use does not come back when jobs end.
        most = {
            item.device.uuid: (item.metrics.free_memory_mb or 0) + reserved.get(item.device.uuid, 0)
            for item in snapshot.devices
            if item.metrics is not None
        }
        needed_mb = self._unbounded_min_free_mb if request.vram_mb is None else request.vram_mb
        busy = {
            item.gpu
            for item in rejections
            if item.code in _TEMPORARY
            and item.gpu in reserved
            and needed_mb + self._margin_mb <= most.get(item.gpu, 0)
        }
        return free, busy

    def _assess(
        self,
        request: ResourceRequest,
        snapshot: HardwareSnapshot,
        *,
        enabled: Mapping[str, bool],
        held: Collection[Reservation],
        group: str | None,
    ) -> tuple[list[_Candidate], list[Rejection]]:
        """Judge every GPU that the job may use, each on its own."""
        devices, rejections = _select_devices(request, snapshot)
        candidates: list[_Candidate] = []
        for device in devices:
            result = self._evaluate(
                request,
                device,
                enabled=enabled.get(device.device.uuid),
                held=[item for item in held if item.gpu_uuid == device.device.uuid],
                sampled_at=snapshot.sampled_at,
                group=group,
            )
            if isinstance(result, Rejection):
                rejections.append(result)
            else:
                candidates.append(result)
        return candidates, rejections

    def _evaluate(
        self,
        request: ResourceRequest,
        snapshot: DeviceSnapshot,
        *,
        enabled: bool | None,
        held: Sequence[Reservation],
        sampled_at: datetime,
        group: str | None,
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
        relatives = sum(item.group == group for item in held) if group is not None else 0
        if relatives and request.placement is Placement.SEPARATE:
            return Rejection(uuid, RejectionCode.SAME_GROUP)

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
        preference = {
            Placement.PACK: 0 if relatives else 1,
            Placement.SPREAD: relatives,
        }.get(request.placement, 0)
        return _Candidate(snapshot, available_mb - needed_mb, len(held), preference)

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


def _select_machines(request: ResourceRequest, telemetry: TelemetryState) -> list[_Machine]:
    """Return the machines that the job may run on, the daemon's own first."""
    local = _Machine(None, telemetry, enabled=True)
    if request.worker in (None, LOCAL_WORKER):
        return [local]
    workers = [_Machine(item.name, item.state, item.enabled) for item in telemetry.workers]
    if request.worker == ANY_WORKER:
        return [local, *workers]
    return [item for item in workers if item.name == request.worker]


def _combine(refusals: Sequence[tuple[_Machine, Decision]]) -> Decision:
    """Explain why no machine suits a job. What concerns single GPUs is the most useful."""
    if len(refusals) == 1:
        return refusals[0][1]
    unusable = [
        {"machine": machine.name or LOCAL_WORKER, "reason": decision.reason}
        for machine, decision in refusals
        if decision.reason not in _ABOUT_GPUS
    ]
    others = [decision for _, decision in refusals if decision.reason in _ABOUT_GPUS]
    if not others:
        return Decision(
            reason=BlockReason.WORKER_UNAVAILABLE,
            details={"machines": unusable},
        )
    closest = max(others, key=lambda decision: decision.details.get("gpus_suitable", 0))
    return Decision(
        reason=closest.reason,
        rejections=tuple(item for decision in others for item in decision.rejections),
        details=closest.details | ({"machines": unusable} if unusable else {}),
    )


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
