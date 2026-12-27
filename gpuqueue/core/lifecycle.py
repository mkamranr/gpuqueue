"""The only code that changes the status of a job, an attempt, or a reservation.

Each operation updates all of them and the event log in the caller's transaction, so they can never
disagree. ``domain.enums`` defines which transitions are legal.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any, Final

from gpuqueue.constants import PAUSED_EXIT_CODE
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
        JobStatus.PAUSING: EventType.JOB_PAUSE_REQUESTED,
        JobStatus.PAUSED: EventType.JOB_PAUSED,
        JobStatus.CANCELLING: EventType.JOB_CANCELLATION_REQUESTED,
        JobStatus.RETRY_WAIT: EventType.JOB_RETRY_SCHEDULED,
        JobStatus.COMPLETED: EventType.JOB_COMPLETED,
        JobStatus.FAILED: EventType.JOB_FAILED,
        JobStatus.CANCELLED: EventType.JOB_CANCELLED,
        JobStatus.TIMED_OUT: EventType.JOB_TIMED_OUT,
        JobStatus.INTERRUPTED: EventType.JOB_INTERRUPTED,
    }
)

WITHDRAWN: Final = "withdrawn"
"""The termination reason of an attempt whose worker never started it."""

# No attempt is in progress in these states, so nothing can be running.
_WITHOUT_PROCESS: Final = frozenset(
    {JobStatus.QUEUED, JobStatus.WAITING, JobStatus.RETRY_WAIT, JobStatus.PAUSED}
)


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
        job_id: str | None = None,
        submitted_by: str | None = None,
    ) -> Job:
        """Create a job in ``QUEUED``."""
        job = self._uow.jobs.create(
            spec,
            now=self._now,
            idempotency_key=idempotency_key,
            request_fingerprint=request_fingerprint,
            job_id=job_id,
            submitted_by=submitted_by,
        )
        self._uow.events.append(job.id, EventType.JOB_SUBMITTED, now=self._now)
        self._uow.events.append(job.id, EventType.JOB_QUEUED, now=self._now)
        return job

    def schedule(
        self,
        job_id: str,
        *,
        expected: JobStatus,
        gpu_uuids: Sequence[str],
        attempt_id: str | None = None,
    ) -> tuple[Job, JobAttempt]:
        """Assign a queued or waiting job to GPUs, creating its attempt and reservations.

        This enforces exclusivity but not memory limits, which are the scheduler's concern. If it
        raises, the caller must let the unit of work roll back.
        """
        job = self._uow.jobs.transition(
            job_id, expected=expected, target=JobStatus.SCHEDULED, now=self._now
        )
        attempt = self._uow.attempts.create(job_id, gpu_uuids=gpu_uuids, attempt_id=attempt_id)
        self._record(
            job,
            expected,
            attempt,
            {
                "gpu_uuid": attempt.gpu_uuid,
                **({"gpu_uuids": list(attempt.gpu_uuids)} if len(attempt.gpu_uuids) > 1 else {}),
                "attempt": attempt.attempt_number,
                **({"worker": attempt.worker} if attempt.worker is not None else {}),
            },
        )
        request = job.spec.resources
        for gpu_uuid in attempt.gpu_uuids:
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

        A terminal ``target``, or ``PAUSED``, releases the reservations, so it asserts that the
        process group is confirmed gone. If that is uncertain, leave the job in its current state.
        ``payload`` is stored in the event and must not contain secrets.
        """
        if target is JobStatus.SCHEDULED:
            raise ValueError("use schedule(), which also creates the attempt")
        if outcome is not None and not (target.is_terminal or target is JobStatus.PAUSED):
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
            self._update_reservations(attempt)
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

        A requested cancellation takes precedence over ``target``, however the process ended. A
        requested pause only does if the program says, by its exit code, that it has paused.
        Otherwise an unsuccessful job is retried if it has retries left, after ``retry_delay``.
        ``None`` means that this ending must not be retried.
        """
        job = self._uow.jobs.get(job_id)
        says_paused = (
            outcome.termination_reason == "exited" and outcome.exit_code == PAUSED_EXIT_CODE
        )
        if job.status is JobStatus.RUNNING and says_paused and self._was_asked_to_pause(job_id):
            # The request was withdrawn after the program had seen it. Carry on from what it saved.
            self.pause(job_id)
            self.conclude(job_id, target=target, outcome=outcome, retry_delay=None)
            return self.resume(job_id)
        if job.status is JobStatus.CANCELLING:
            return self.advance(
                job_id,
                expected=JobStatus.CANCELLING,
                target=JobStatus.CANCELLED,
                outcome=Outcome(exit_code=outcome.exit_code, termination_reason="cancelled"),
            )
        if job.status is JobStatus.PAUSING and says_paused:
            return self.advance(
                job_id,
                expected=JobStatus.PAUSING,
                target=JobStatus.PAUSED,
                outcome=Outcome(exit_code=outcome.exit_code, termination_reason="paused"),
            )
        self.advance(job_id, expected=job.status, target=target, outcome=outcome)
        attempts = sum(
            attempt.status is not AttemptStatus.PAUSED and attempt.termination_reason != WITHDRAWN
            for attempt in self._uow.attempts.list_for_job(job_id)
        )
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

    def withdraw(self, job_id: str, *, error_message: str) -> Job:
        """Queue a job again that was assigned to a worker but certainly never started there.

        This is not the job's fault, so it does not use up a retry.
        """
        self.advance(
            job_id,
            expected=JobStatus.SCHEDULED,
            target=JobStatus.INTERRUPTED,
            outcome=Outcome(termination_reason=WITHDRAWN, error_message=error_message),
        )
        self.advance(
            job_id,
            expected=JobStatus.INTERRUPTED,
            target=JobStatus.RETRY_WAIT,
            payload={"reason": WITHDRAWN},
        )
        return self.advance(job_id, expected=JobStatus.RETRY_WAIT, target=JobStatus.QUEUED)

    def was_started(self, attempt: JobAttempt) -> bool:
        """Whether launching was ever allowed, even if the attempt is being cancelled by now."""
        if attempt.status is AttemptStatus.SCHEDULED:
            return False
        event = self._uow.events.latest(attempt.job_id, EventType.JOB_STARTING)
        return event is not None and event.attempt_id == attempt.id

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

    def pause(self, job_id: str) -> Job:
        """Hold back a job that has no process, or ask a running one to save its work and exit.

        ``PAUSING`` only records the request, which the program looks for. Repeating it is harmless.
        """
        job = self._uow.jobs.get(job_id)
        if job.status in (JobStatus.PAUSING, JobStatus.PAUSED):
            return job
        details = {"job_id": job_id, "status": job.status.value}
        if job.status is JobStatus.RUNNING:
            if not job.spec.execution.pausable:
                raise ConflictError(
                    f"Job '{job_id}' was not submitted as pausable, so its program would not know "
                    "that it should save its work.",
                    details=details,
                )
            return self.advance(job_id, expected=job.status, target=JobStatus.PAUSING)
        if job.status not in _WITHOUT_PROCESS:
            raise ConflictError(
                f"Job '{job_id}' is {job.status} and cannot be paused; only jobs that wait or run "
                "can.",
                details=details,
            )
        return self.advance(job_id, expected=job.status, target=JobStatus.PAUSED)

    def resume(self, job_id: str) -> Job:
        """Queue a paused job, or withdraw a request that its program has not yet followed."""
        job = self._uow.jobs.get(job_id)
        if job.status is JobStatus.PAUSED:
            return self.advance(job_id, expected=job.status, target=JobStatus.QUEUED)
        if job.status is JobStatus.PAUSING:
            return self.advance(job_id, expected=job.status, target=JobStatus.RUNNING)
        raise ConflictError(
            f"Job '{job_id}' is {job.status} and cannot be resumed; only paused jobs can.",
            details={"job_id": job_id, "status": job.status.value},
        )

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

    def _was_asked_to_pause(self, job_id: str) -> bool:
        """Whether the attempt in progress was asked to, even if no longer."""
        attempt = self._uow.attempts.latest_for_job(job_id)
        event = self._uow.events.latest(job_id, EventType.JOB_PAUSE_REQUESTED)
        return attempt is not None and event is not None and event.attempt_id == attempt.id

    def _update_reservations(self, attempt: JobAttempt) -> None:
        """Bring the attempt's reservations in line with its new status."""
        if attempt.status.is_terminal:
            target = ReservationStatus.RELEASED
        elif attempt.status is AttemptStatus.RUNNING:
            target = ReservationStatus.ACTIVE
        elif attempt.status is AttemptStatus.CANCELLING:
            target = ReservationStatus.RELEASING
        else:
            return
        held = self._uow.reservations.list_held_for_attempt(attempt.id)
        if not held:
            raise ConflictError(
                f"Attempt '{attempt.id}' holds no reservation.", details={"attempt_id": attempt.id}
            )
        for reservation in held:
            if reservation.status is target:
                continue  # Running on, after a request to pause was withdrawn.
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
        withdrawn = previous is JobStatus.PAUSING and job.status is JobStatus.RUNNING
        self._uow.events.append(
            job.id,
            EventType.JOB_PAUSE_WITHDRAWN if withdrawn else _EVENTS[job.status],
            now=self._now,
            attempt_id=attempt.id if attempt else None,
            payload={**payload, "from": previous.value, "to": job.status.value},
        )
