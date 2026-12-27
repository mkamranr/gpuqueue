"""A description of the queue as the scheduler sees it, for people."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from gpuqueue.config import SchedulerConfig
from gpuqueue.core.priority import effective_priority, order_queue
from gpuqueue.core.resource_manager import Decision, ResourceManager
from gpuqueue.database import Database
from gpuqueue.domain import Job, JobStatus, Reservation
from gpuqueue.telemetry import TelemetryState

PENDING_STATUSES: Final = (JobStatus.QUEUED, JobStatus.WAITING)


@dataclass(frozen=True, slots=True)
class QueuedJob:
    job: Job
    raised_by: float
    """How many priority levels waiting has added."""
    decision: Decision
    """What the scheduler would decide now."""


@dataclass(frozen=True, slots=True)
class QueueState:
    assigned: Sequence[tuple[Job, Reservation]]
    """Jobs that hold a reservation, oldest reservation first."""
    waiting: Sequence[QueuedJob]
    """In the order in which the scheduler considers them; the first few only."""
    waiting_total: int
    retrying: Sequence[Job]
    """Jobs in ``RETRY_WAIT``, next one first."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


class QueueView:
    """Reads the queue. It applies the scheduler's own rules, but reserves nothing."""

    def __init__(
        self,
        database: Database,
        *,
        telemetry: Callable[[], TelemetryState],
        resources: ResourceManager,
        config: SchedulerConfig,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._database = database
        self._telemetry = telemetry
        self._resources = resources
        self._config = config
        self._clock = clock

    def read(self, *, limit: int) -> QueueState:
        with self._database.read() as uow:
            pending = uow.jobs.list_by_status(PENDING_STATUSES)
            retrying = uow.jobs.list_by_status((JobStatus.RETRY_WAIT,))
            held = uow.reservations.list_held()
            enabled = {device.uuid: device.enabled for device in uow.gpus.list()}
            assigned = [(uow.jobs.get(item.job_id), item) for item in held]
        now, telemetry = self._clock(), self._telemetry()
        return QueueState(
            assigned=assigned,
            waiting=[
                QueuedJob(
                    job,
                    effective_priority(job, now=now, config=self._config) - job.spec.priority,
                    self._resources.decide(
                        job.spec.resources, telemetry=telemetry, enabled=enabled, held=held
                    ),
                )
                for job in order_queue(pending, now=now, config=self._config)[:limit]
            ],
            waiting_total=len(pending),
            retrying=sorted(retrying, key=lambda job: (job.retry_at or now, job.id)),
        )
