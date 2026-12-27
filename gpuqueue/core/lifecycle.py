"""The only code that changes the status of a job, an attempt, or a reservation.

Each operation updates all of them and the event log in the caller's transaction, so they can never
disagree. ``domain.enums`` defines which transitions are legal.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any, Final

from gpuqueue.database import UnitOfWork
from gpuqueue.domain import (
    AttemptStatus,
    EventType,
    Job,
    JobAttempt,
    JobSpec,
    JobStatus,
    ReservationStatus,
)
from gpuqueue.domain.enums import JOB_TRANSITIONS
from gpuqueue.exceptions import ConflictError

type RetryDelay = Callable[[int], float]
"""Maps the number of failed attempts to the seconds to wait before the next."""

_EVENTS: Final[Mapping[JobStatus, EventType]] = MappingProxyType(
    {
        JobStatus.QUEUED: EventType.JOB_QUEUED,
        JobStatus.WAITING: EventType.JOB_WAITING,
        JobStatus.SCHEDULED: EventType.JOB_SCHEDULED,
        JobStatus.STARTING: EventType.JOB_STARTING,
        JobStatus.RUNNING: EventType.JOB_STARTED,
        JobStatus.CANCELLING: EventType.JOB_CANCELLATION_REQUESTED,
        JobStatus.RETRY_WAIT: EventType.JOB_RETRY_SCHEDULED,
        JobStatus.COMPLETED: EventType.JOB_COMPLETED,
        JobStatus.FAILED: EventType.JOB_FAILED,
        JobStatus.CANCELLED: EventType.JOB_CANCELLED,
        JobStatus.TIMED_OUT: EventType.JOB_TIMED_OUT,
        JobStatus.INTERRUPTED: EventType.JOB_INTERRUPTED,
    }
)

# No attempt is in progress in these states, so nothing can be running.
_WITHOUT_PROCESS: Final = frozenset({JobStatus.QUEUED, JobStatus.WAITING, JobStatus.RETRY_WAIT})


@dataclass(frozen=True, slots=True)
class Outcome:
    """How an execution ended."""

    exit_code: int | None = None
    termination_reason: str | None = None
    error_message: str | None = None


class JobLifecycle:
    """Lifecycle operations within one unit of work, all stamped with the same time."""

    def __init__(self, uow: UnitOfWork, *, now: datetime) -> None:
        self._uow = uow
        self._now = now

    def submit(
        self,
        spec: JobSpec,
        *,
        idempotency_key: str | None = None,
        request_fingerprint: str | None = None,
    ) -> Job:
        """Create a job in ``QUEUED``."""
        job = self._uow.jobs.create(
            spec,
            now=self._now,
            idempotency_key=idempotency_key,
            request_fingerprint=request_fingerprint,
        )
        self._uow.events.append(job.id, EventType.JOB_SUBMITTED, now=self._now)
        self._uow.events.append(job.id, EventType.JOB_QUEUED, now=self._now)
        return job

    def schedule(
        self, job_id: str, *, expected: JobStatus, gpu_uuid: str
    ) -> tuple[Job, JobAttempt]:
        """Assign a queued or waiting job to a GPU, creating its attempt and reservation.

        This enforces exclusivity but not memory limits, which are the scheduler's concern. If it
        raises, the caller must let the unit of work roll back.
        """
        job = self._uow.jobs.transition(
            job_id, expected=expected, target=JobStatus.SCHEDULED, now=self._now
        )
        attempt = self._uow.attempts.create(job_id, gpu_uuid=gpu_uuid)
        self._record(
            job, expected, attempt, {"gpu_uuid": gpu_uuid, "attempt": attempt.attempt_number}
        )
        request = job.spec.resources
        reservation = self._uow.reservations.create_pending(
            attempt_id=attempt.id,
            gpu_uuid=gpu_uuid,
            reserved_memory_mb=request.vram_mb,
            exclusive=request.requires_whole_gpu,
            now=self._now,
        )
        self._uow.events.append(
            job_id,
            EventType.RESOURCE_RESERVED,
            now=self._now,
            attempt_id=attempt.id,
            payload={
                "gpu_uuid": gpu_uuid,
                "reserved_memory_mb": reservation.reserved_memory_mb,
                "exclusive": reservation.exclusive,
            },
        )
        return job, attempt

    def advance(
        self,
        job_id: str,
        *,
        expected: JobStatus,
        target: JobStatus,
        outcome: Outcome | None = None,
        payload: Mapping[str, Any] | None = None,
        retry_at: datetime | None = None,
    ) -> Job:
        """Move a job, and its attempt if one is in progress, from ``expected`` to ``target``.

        A terminal ``target`` releases the reservation, so it asserts that the process group is
        confirmed gone. If that is uncertain, leave the job in its current state. ``payload`` is
        stored in the event and must not contain secrets.
        """
        if target is JobStatus.SCHEDULED:
            raise ValueError("use schedule(), which also creates the attempt")
        if outcome is not None and not target.is_terminal:
            raise ValueError("an outcome can only be recorded with a terminal state")
        if target is JobStatus.RETRY_WAIT and retry_at is None:
            retry_at = self._now
        result = outcome or Outcome()
        job = self._uow.jobs.transition(
            job_id,
            expected=expected,
            target=target,
            now=self._now,
            error_message=result.error_message,
            retry_at=retry_at,
        )
        details = dict(payload or {})
        if outcome is not None:
            details["exit_code"] = outcome.exit_code
            details["termination_reason"] = outcome.termination_reason

        attempt: JobAttempt | None = None
        if expected not in _WITHOUT_PROCESS and not expected.is_terminal:
            attempt = self._uow.attempts.latest_for_job(job_id)
            if attempt is None:
                raise ConflictError(
                    f"Job '{job_id}' is {expected} but has no attempt.",
                    details={"job_id": job_id},
                )
            attempt = self._uow.attempts.transition(
                attempt.id,
                expected=AttemptStatus(expected.value),
                target=AttemptStatus(target.value),
                now=self._now,
                exit_code=result.exit_code,
                termination_reason=result.termination_reason,
                error_message=result.error_message,
            )
        elif expected is JobStatus.RETRY_WAIT and target is JobStatus.QUEUED:
            # Progress described the previous attempt.
            job = self._uow.jobs.clear_progress(job_id, now=self._now)
        self._record(job, expected, attempt, details)
        if attempt is not None:
            self._update_reservation(attempt)
        return job

    def conclude(
        self,
        job_id: str,
        *,
        target: JobStatus,
        outcome: Outcome,
        retry_delay: RetryDelay | None,
    ) -> Job:
        """End the attempt in progress, whose processes must be confirmed gone.

        A requested cancellation takes precedence over ``target``, however the process ended.
        Otherwise an unsuccessful job is retried if it has retries left, after ``retry_delay``.
        ``None`` means that this ending must not be retried.
        """
        job = self._uow.jobs.get(job_id)
        if job.status is JobStatus.CANCELLING:
            return self.advance(
                job_id,
                expected=JobStatus.CANCELLING,
                target=JobStatus.CANCELLED,
                outcome=Outcome(exit_code=outcome.exit_code, termination_reason="cancelled"),
            )
        self.advance(job_id, expected=job.status, target=target, outcome=outcome)
        attempts = len(self._uow.attempts.list_for_job(job_id))
        if (
            retry_delay is not None
            and target is not JobStatus.COMPLETED
            and attempts <= job.spec.execution.retries
        ):
            delay = retry_delay(attempts)
            self.advance(
                job_id,
                expected=target,
                target=JobStatus.RETRY_WAIT,
                retry_at=self._now + timedelta(seconds=delay),
                payload={
                    "reason": outcome.termination_reason,
                    "failed_attempt": attempts,
                    "retries_allowed": job.spec.execution.retries,
                    "delay_seconds": delay,
                },
            )
            if delay <= 0:
                self.advance(job_id, expected=JobStatus.RETRY_WAIT, target=JobStatus.QUEUED)
        return self._uow.jobs.get(job_id)

    def retry(self, job_id: str) -> Job:
        """Queue an unsuccessful job now, regardless of its retry limit or of a pending delay."""
        job = self._uow.jobs.get(job_id)
        if job.status is JobStatus.RETRY_WAIT:
            return self.advance(job_id, expected=JobStatus.RETRY_WAIT, target=JobStatus.QUEUED)
        if JobStatus.RETRY_WAIT not in JOB_TRANSITIONS[job.status]:
            raise ConflictError(
                f"Job '{job_id}' is {job.status} and cannot be retried; only jobs that failed, "
                "timed out, or were interrupted can.",
                details={"job_id": job_id, "status": job.status.value},
            )
        self.advance(
            job_id,
            expected=job.status,
            target=JobStatus.RETRY_WAIT,
            payload={"reason": "requested"},
        )
        return self.advance(job_id, expected=JobStatus.RETRY_WAIT, target=JobStatus.QUEUED)

    def request_cancellation(self, job_id: str) -> Job:
        """Cancel a job that has not been scheduled, or ask for a scheduled one to be stopped.

        ``CANCELLING`` only records the request. Whoever supervises the attempt must confirm that
        nothing is running before moving the job to ``CANCELLED``. Repeating a request is harmless.
        """
        job = self._uow.jobs.get(job_id)
        if job.status is JobStatus.CANCELLING:
            return job
        if job.status.is_terminal:
            raise ConflictError(
                f"Job '{job_id}' has already finished and cannot be cancelled.",
                details={"job_id": job_id, "status": job.status.value},
            )
        target = JobStatus.CANCELLED if job.status in _WITHOUT_PROCESS else JobStatus.CANCELLING
        return self.advance(job_id, expected=job.status, target=target)

    def _update_reservation(self, attempt: JobAttempt) -> None:
        """Bring the attempt's reservation in line with its new status."""
        if attempt.status.is_terminal:
            target = ReservationStatus.RELEASED
        elif attempt.status is AttemptStatus.RUNNING:
            target = ReservationStatus.ACTIVE
        elif attempt.status is AttemptStatus.CANCELLING:
            target = ReservationStatus.RELEASING
        else:
            return
        reservation = self._uow.reservations.get_held_for_attempt(attempt.id)
        if reservation is None:
            raise ConflictError(
                f"Attempt '{attempt.id}' holds no reservation.", details={"attempt_id": attempt.id}
            )
        self._uow.reservations.transition(
            reservation.id, expected=reservation.status, target=target, now=self._now
        )
        if target is ReservationStatus.RELEASED:
            self._uow.events.append(
                attempt.job_id,
                EventType.RESOURCE_RELEASED,
                now=self._now,
                attempt_id=attempt.id,
                payload={"gpu_uuid": reservation.gpu_uuid},
            )

    def _record(
        self,
        job: Job,
        previous: JobStatus,
        attempt: JobAttempt | None,
        payload: Mapping[str, Any],
    ) -> None:
        self._uow.events.append(
            job.id,
            _EVENTS[job.status],
            now=self._now,
            attempt_id=attempt.id if attempt else None,
            payload={**payload, "from": previous.value, "to": job.status.value},
        )
