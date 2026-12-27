"""The rules that depend on other jobs: quotas, and who may go ahead of whom.

The scheduler and the queue view both use them, so that what people are told is what happens.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Self

from gpuqueue.config import QuotaConfig, SchedulerConfig
from gpuqueue.core.resource_manager import BlockReason, Decision, ResourceManager
from gpuqueue.database import UnitOfWork
from gpuqueue.domain import Job, Reservation, ResourceRequest
from gpuqueue.domain.resources import MB_PER_GB
from gpuqueue.telemetry import TelemetryState

EVERY_OTHER_GROUP = "*"


@dataclass(frozen=True, slots=True)
class Holdings:
    """The recorded devices and unreleased reservations at one moment."""

    enabled: dict[str, bool]
    reservations: Sequence[Reservation]

    @classmethod
    def load(cls, uow: UnitOfWork) -> Self:
        return cls(
            {device.uuid: device.enabled for device in uow.gpus.list()},
            uow.reservations.list_held(),
        )


@dataclass(frozen=True, slots=True)
class Hold:
    """GPUs on which nothing new starts until one long-waiting job has them."""

    job_id: str
    gpu_uuids: tuple[str, ...]


class QueuePass:
    """One pass through the queue, in order. What happened to earlier jobs affects later ones."""

    def __init__(
        self,
        resources: ResourceManager,
        config: SchedulerConfig,
        *,
        now: datetime,
        previous_hold: Hold | None,
    ) -> None:
        self._resources = resources
        self._config = config
        self._now = now
        self._previous_hold = previous_hold
        self._someone_is_first = False
        self.hold: Hold | None = None

    def consider(self, job: Job, *, telemetry: TelemetryState, holdings: Holdings) -> Decision:
        """Decide about the next job, and remember what that means for those behind it."""
        decision = self.decide(job, telemetry=telemetry, holdings=holdings)
        if not decision.gpu_uuids and decision.reason in _WAITING_FOR_A_GPU:
            self._protect(job, telemetry=telemetry, holdings=holdings)
        return decision

    def decide(self, job: Job, *, telemetry: TelemetryState, holdings: Holdings) -> Decision:
        if self._someone_is_first:
            return Decision(reason=BlockReason.BEHIND_ANOTHER_JOB)
        request, group = job.spec.resources, job.spec.group
        quota = find_quota(self._config.quotas, group)
        if quota is not None:
            held = [item for item in holdings.reservations if item.group == group]
            if (excess := _excess(quota, request, held)) is not None:
                return Decision(reason=BlockReason.QUOTA_EXCEEDED, details=excess)
        return self._resources.decide(
            request,
            telemetry=telemetry,
            enabled=holdings.enabled,
            held=holdings.reservations,
            group=group,
            kept_free=self.hold.gpu_uuids if self.hold and self.hold.job_id != job.id else (),
        )

    def _protect(self, job: Job, *, telemetry: TelemetryState, holdings: Holdings) -> None:
        """Keep others from delaying ``job`` further, if the policy says so and it can help.

        It cannot if the job waits for something other than the end of jobs that run here. Then
        the others would be held up for nothing.
        """
        if self.hold is not None or self._config.policy == "backfill":
            return
        waited = (self._now - job.created_at).total_seconds()
        if self._config.policy == "reserve" and waited < self._config.reserve_after_seconds:
            return
        previous = self._previous_hold
        gpu_uuids = self._resources.worth_waiting_for(
            job.spec.resources,
            telemetry=telemetry,
            enabled=holdings.enabled,
            held=holdings.reservations,
            group=job.spec.group,
            # Changing to other GPUs would throw away the waiting done so far.
            preferred=previous.gpu_uuids if previous and previous.job_id == job.id else (),
        )
        if not gpu_uuids:
            return
        if self._config.policy == "strict":
            self._someone_is_first = True
        else:
            self.hold = Hold(job.id, gpu_uuids)


_WAITING_FOR_A_GPU = frozenset({BlockReason.NO_ELIGIBLE_GPU, BlockReason.NOT_ENOUGH_GPUS})


def find_quota(quotas: Mapping[str, QuotaConfig], group: str | None) -> QuotaConfig | None:
    """Return the limits of a group. Jobs without a group count as one group of their own."""
    if group is not None and group in quotas:
        return quotas[group]
    return quotas.get(EVERY_OTHER_GROUP)


def quota_problem(quota: QuotaConfig, request: ResourceRequest) -> str | None:
    """Say why a job could never start under ``quota``, even if nothing else ran."""
    if quota.max_vram_gb is not None and request.vram_mb is None:
        return "is required, because the quota of the job's group limits memory"
    if (excess := _excess(quota, request, [])) is None:
        return None
    return f"needs {excess['needed']}, but the quota of its group is {excess['allowed']} " + (
        "MB" if excess["limit"] == "max_vram_gb" else "GPUs"
    )


def _excess(
    quota: QuotaConfig, request: ResourceRequest, held: Sequence[Reservation]
) -> dict[str, Any] | None:
    """Return the first limit that one more job would exceed."""
    limits = []
    if quota.max_jobs is not None:
        limits.append(("max_jobs", quota.max_jobs, len({item.attempt_id for item in held}), 1))
    if quota.max_gpus is not None:
        limits.append(("max_gpus", quota.max_gpus, len(held), request.gpu_count))
    if quota.max_vram_gb is not None:
        allowed = math.floor(quota.max_vram_gb * MB_PER_GB)
        if request.vram_mb is None or any(item.reserved_memory_mb is None for item in held):
            # Unknown is not zero: nothing can be added to it.
            return {"limit": "max_vram_gb", "allowed": allowed, "in_use": None, "needed": None}
        in_use = sum(item.reserved_memory_mb or 0 for item in held)
        limits.append(("max_vram_gb", allowed, in_use, request.vram_mb * request.gpu_count))
    for name, allowed, in_use, needed in limits:
        if in_use + needed > allowed:
            return {"limit": name, "allowed": allowed, "in_use": in_use, "needed": needed}
    return None
