"""The scheduler: matches waiting jobs to GPUs and hands them to a dispatcher."""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Self

from gpuqueue.config import SchedulerConfig
from gpuqueue.core.dispatch import Dispatcher
from gpuqueue.core.lifecycle import JobLifecycle, Outcome, RetryDelay
from gpuqueue.core.priority import order_queue
from gpuqueue.core.resource_manager import Decision, ResourceManager
from gpuqueue.database import Database, UnitOfWork
from gpuqueue.domain import EventType, Job, JobAttempt, JobStatus, Reservation
from gpuqueue.exceptions import DispatchError, StaleStateError
from gpuqueue.logging import get_logger
from gpuqueue.metrics import RuntimeMetrics
from gpuqueue.periodic import PeriodicThread
from gpuqueue.telemetry import TelemetryState

_PENDING: Final = (JobStatus.QUEUED, JobStatus.WAITING)

_log = get_logger("scheduler")


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class _Blocked:
    """What has already been reported about a waiting job, to avoid repeating it every cycle."""

    signature: tuple[object, ...]
    bypass_reported: bool = False


@dataclass(frozen=True, slots=True)
class _Holdings:
    """The recorded devices and unreleased reservations at one moment."""

    enabled: dict[str, bool]
    reservations: Sequence[Reservation]

    @classmethod
    def load(cls, uow: UnitOfWork) -> Self:
        return cls(
            {device.uuid: device.enabled for device in uow.gpus.list()},
            uow.reservations.list_held(),
        )


class Scheduler:
    """Decides which jobs run. It never starts, stops, or watches a process itself."""

    def __init__(
        self,
        database: Database,
        *,
        telemetry: Callable[[], TelemetryState],
        resources: ResourceManager,
        dispatcher: Dispatcher,
        config: SchedulerConfig,
        retry_delay: RetryDelay,
        metrics: RuntimeMetrics | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._database = database
        self._telemetry = telemetry
        self._resources = resources
        self._dispatcher = dispatcher
        self._config = config
        self._retry_delay = retry_delay
        self._metrics = metrics or RuntimeMetrics()
        self._clock = clock
        self._blocked: dict[str, _Blocked] = {}
        self._thread = PeriodicThread(
            "scheduler", self.schedule_once, interval_seconds=config.interval_ms / 1000
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self, *, timeout_seconds: float = 5) -> None:
        self._thread.stop(timeout_seconds=timeout_seconds)

    def schedule_once(self) -> list[str]:
        """Consider every waiting job once and return the IDs of those dispatched, in order.

        A job that does not fit is passed over, so it cannot block smaller jobs behind it.
        """
        started, failed = time.monotonic(), True
        try:
            dispatched = self._schedule_once()
            failed = False
        finally:
            self._metrics.scheduler_cycle(time.monotonic() - started, failed=failed)
        return dispatched

    def _schedule_once(self) -> list[str]:
        self._queue_due_retries()
        with self._database.read() as uow:
            queue = uow.jobs.list_by_status(_PENDING)
            holdings = _Holdings.load(uow)
        queue = order_queue(queue, now=self._clock(), config=self._config)
        self._blocked = {job.id: self._blocked[job.id] for job in queue if job.id in self._blocked}

        dispatched: list[str] = []
        refused: list[tuple[Job, Decision]] = []
        bypassed: dict[str, str] = {}
        for job in queue:
            try:
                result = self._try_schedule(job, holdings)
                if result is None:
                    continue
                if isinstance(result, Decision):
                    refused.append((job, result))
                    continue
                for skipped, _ in refused:
                    bypassed.setdefault(skipped.id, job.id)
                accepted = self._dispatch(*result)
                with self._database.read() as uow:
                    holdings = _Holdings.load(uow)
                if accepted:
                    dispatched.append(job.id)
            except Exception:
                # One faulty job must not keep every job behind it from running.
                _log.exception("scheduler.job_failed", job_id=job.id)
        self._report_refusals(refused, bypassed)
        return dispatched

    def _queue_due_retries(self) -> None:
        now = self._clock()
        with self._database.read() as uow:
            if not uow.jobs.list_due_retries(now):
                return
        with self._database.write() as uow:
            for job in uow.jobs.list_due_retries(now):
                JobLifecycle(uow, now=now).advance(
                    job.id, expected=JobStatus.RETRY_WAIT, target=JobStatus.QUEUED
                )

    def _try_schedule(
        self, job: Job, holdings: _Holdings
    ) -> tuple[Job, JobAttempt] | Decision | None:
        """Reserve a GPU for ``job``, or explain why not. ``None`` means the job has moved on."""
        # Most waiting jobs are refused, so find that out without taking the write lock.
        decision = self._decide(job, holdings)
        if decision.gpu_uuid is None:
            return decision
        try:
            with self._database.write() as uow:
                # Decide again under the lock: a GPU may have been disabled in between.
                decision = self._decide(job, _Holdings.load(uow))
                if decision.gpu_uuid is None:
                    return decision
                scheduled, attempt = JobLifecycle(uow, now=self._clock()).schedule(
                    job.id, expected=job.status, gpu_uuid=decision.gpu_uuid
                )
        except StaleStateError:
            return None  # Cancelled since the queue was read.
        if attempt.attempt_number == 1:
            self._metrics.scheduling_delay((self._clock() - job.created_at).total_seconds())
        _log.info("job.scheduled", job_id=job.id, attempt_id=attempt.id, gpu_uuid=decision.gpu_uuid)
        return scheduled, attempt

    def _decide(self, job: Job, holdings: _Holdings) -> Decision:
        return self._resources.decide(
            job.spec.resources,
            telemetry=self._telemetry(),
            enabled=holdings.enabled,
            held=holdings.reservations,
        )

    def _dispatch(self, job: Job, attempt: JobAttempt) -> bool:
        try:
            self._dispatcher.dispatch(job, attempt)
        except DispatchError as exc:
            _log.error(
                "job.dispatch_failed",
                job_id=job.id,
                attempt_id=attempt.id,
                error_code=exc.code,
                error=exc.message,
            )
            self._abandon(job.id, exc)
            return False
        except Exception:
            # Whether a process exists is unknown, so the reservation must stay held.
            _log.exception(
                "job.dispatch_uncertain",
                job_id=job.id,
                attempt_id=attempt.id,
                gpu_uuid=attempt.gpu_uuid,
            )
            return False
        return True

    def _abandon(self, job_id: str, error: DispatchError) -> None:
        """End an attempt that is known to have no process."""
        with self._database.write() as uow:
            JobLifecycle(uow, now=self._clock()).conclude(
                job_id,
                target=JobStatus.FAILED,
                outcome=Outcome(termination_reason="dispatch_failed", error_message=error.message),
                retry_delay=self._retry_delay,
            )

    def _report_refusals(
        self, refused: Sequence[tuple[Job, Decision]], bypassed: dict[str, str]
    ) -> None:
        """Record new or changed explanations, in one transaction."""
        news: list[tuple[Job, Decision, bool, str | None]] = []
        for job, decision in refused:
            known = self._blocked.get(job.id)
            changed = known is None or known.signature != decision.signature
            already_reported = known is not None and known.bypass_reported and not changed
            bypassed_by = None if already_reported else bypassed.get(job.id)
            if changed or bypassed_by is not None:
                news.append((job, decision, changed, bypassed_by))
        if not news:
            return

        now = self._clock()
        with self._database.write() as uow:
            lifecycle = JobLifecycle(uow, now=now)
            for job, decision, changed, bypassed_by in news:
                if uow.jobs.get(job.id).status is not job.status:
                    continue  # Cancelled since the queue was read.
                if changed and job.status is JobStatus.QUEUED:
                    lifecycle.advance(
                        job.id,
                        expected=JobStatus.QUEUED,
                        target=JobStatus.WAITING,
                        payload=decision.explain(),
                    )
                elif changed:
                    uow.events.append(
                        job.id,
                        EventType.SCHEDULER_NO_ELIGIBLE_GPU,
                        now=now,
                        payload=decision.explain(),
                    )
                if bypassed_by is not None:
                    uow.events.append(
                        job.id,
                        EventType.SCHEDULER_JOB_BYPASSED,
                        now=now,
                        payload={"bypassed_by": bypassed_by},
                    )
        for job, decision, _, bypassed_by in news:
            # Reaching here unchanged means that only the bypass was news.
            self._blocked[job.id] = _Blocked(
                decision.signature, bypass_reported=bypassed_by is not None
            )
