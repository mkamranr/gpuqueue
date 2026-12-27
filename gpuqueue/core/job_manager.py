"""Accepting, reading, and cancelling jobs on behalf of clients."""

import hashlib
import json
import os
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from gpuqueue.config import ExecutionConfig, GPUConfig
from gpuqueue.constants import DEFAULT_PAGE_SIZE, ENV_PREFIX, PROGRESS_EVENT_INTERVAL_SECONDS
from gpuqueue.core.lifecycle import JobLifecycle
from gpuqueue.core.progress import ProgressTokens
from gpuqueue.core.working_dir import resolve_working_dir
from gpuqueue.database import Database, Page, UnitOfWork
from gpuqueue.domain import (
    EventType,
    Job,
    JobAttempt,
    JobEvent,
    JobLog,
    JobPriority,
    JobSpec,
    JobStatus,
    LogStream,
)
from gpuqueue.exceptions import (
    AuthenticationError,
    IdempotencyKeyReusedError,
    InvalidJobError,
    NotFoundError,
)
from gpuqueue.logging import get_logger

# GPUQueue assigns the device; a value from the user would contradict its accounting.
_MANAGED_VARIABLES: Final = frozenset({"CUDA_VISIBLE_DEVICES"})

_NOT_REPORTING: Final = "A valid progress token for the attempt in progress is required."

_log = get_logger("jobs")


@dataclass(frozen=True, slots=True)
class JobDetail:
    job: Job
    latest_attempt: JobAttempt | None


def _utc_now() -> datetime:
    return datetime.now(UTC)


class JobManager:
    """Applies server policy to requests. It never decides when or where a job runs."""

    def __init__(
        self,
        database: Database,
        *,
        execution: ExecutionConfig,
        gpu: GPUConfig,
        progress_tokens: ProgressTokens,
        allowed_working_dirs: Sequence[Path] = (),
        on_cancelling: Callable[[str], None] | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._database = database
        self._execution = execution
        self._gpu = gpu
        self._progress_tokens = progress_tokens
        self._allowed_working_dirs = allowed_working_dirs
        self._on_cancelling = on_cancelling
        self._clock = clock

    def submit(self, spec: JobSpec, *, idempotency_key: str | None = None) -> Job:
        """Check a job against server policy and queue it.

        Repeating a request with the same ``idempotency_key`` returns the job it created before.
        """
        fingerprint = _fingerprint(spec)
        if idempotency_key is not None:
            # Before the policy check: a job already accepted must not now be reported as refused.
            with self._database.read() as uow:
                existing = _find_submitted(uow, idempotency_key, fingerprint)
            if existing is not None:
                return existing
        self._check_policy(spec)
        resolved = self._apply_defaults(spec)
        with self._database.write() as uow:
            if idempotency_key is not None:
                # Again, under the write lock, in case of simultaneous requests.
                existing = _find_submitted(uow, idempotency_key, fingerprint)
                if existing is not None:
                    return existing
            job = JobLifecycle(uow, now=self._clock()).submit(
                resolved, idempotency_key=idempotency_key, request_fingerprint=fingerprint
            )
        _log.info("job.submitted", job_id=job.id, priority=spec.priority.label)
        return job

    def get(self, job_id: str) -> JobDetail:
        with self._database.read() as uow:
            return JobDetail(uow.jobs.get(job_id), uow.attempts.latest_for_job(job_id))

    def list(
        self,
        *,
        statuses: Collection[JobStatus] | None = None,
        priority: JobPriority | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> Page[Job]:
        with self._database.read() as uow:
            return uow.jobs.list(
                statuses=statuses,
                priority=priority,
                created_after=created_after,
                created_before=created_before,
                limit=limit,
                offset=offset,
            )

    def count_by_status(self) -> dict[JobStatus, int]:
        with self._database.read() as uow:
            return uow.jobs.count_by_status()

    def list_events(
        self, job_id: str, *, limit: int = DEFAULT_PAGE_SIZE, offset: int = 0
    ) -> Page[JobEvent]:
        """Return a job's events, oldest first."""
        with self._database.read() as uow:
            uow.jobs.get(job_id)
            return uow.events.list_for_job(job_id, limit=limit, offset=offset)

    def retry(self, job_id: str) -> Job:
        """Queue a failed, timed-out, or interrupted job for another attempt now."""
        with self._database.write() as uow:
            job = JobLifecycle(uow, now=self._clock()).retry(job_id)
        _log.info("job.retry_accepted", job_id=job_id)
        return job

    def authenticate_attempt(self, job_id: str, token: str) -> str:
        """Return the ID of the attempt in progress if ``token`` belongs to it.

        Every failure looks the same, so that the answer does not reveal which jobs exist.
        """
        with self._database.read() as uow:
            attempt = uow.attempts.latest_for_job(job_id)
        if (
            attempt is None
            or attempt.status.is_terminal
            or not self._progress_tokens.is_valid(token, attempt.id)
        ):
            raise AuthenticationError(_NOT_REPORTING)
        return attempt.id

    def report_progress(self, attempt_id: str, changes: Mapping[str, Any]) -> Job:
        """Update ``progress_percent`` and ``progress_message``, keeping any that is not given.

        ``attempt_id`` must come from ``authenticate_attempt``.
        """
        now = self._clock()
        with self._database.write() as uow:
            attempt = uow.attempts.get(attempt_id)
            if attempt.status.is_terminal:
                raise AuthenticationError(_NOT_REPORTING)  # It has ended since.
            job = uow.jobs.get(attempt.job_id)
            job = uow.jobs.set_progress(
                job.id,
                percent=changes.get("progress_percent", job.progress_percent),
                message=changes.get("progress_message", job.progress_message),
                now=now,
            )
            last = uow.events.latest(job.id, EventType.JOB_PROGRESS_UPDATED)
            if (
                last is None
                or last.attempt_id != attempt_id
                or (now - last.created_at).total_seconds() >= PROGRESS_EVENT_INTERVAL_SECONDS
            ):
                uow.events.append(
                    job.id,
                    EventType.JOB_PROGRESS_UPDATED,
                    now=now,
                    attempt_id=attempt_id,
                    payload={
                        "progress_percent": job.progress_percent,
                        "progress_message": job.progress_message,
                    },
                )
        return job

    def find_log(
        self, job_id: str, stream: LogStream, *, attempt_number: int | None = None
    ) -> tuple[int, JobLog | None]:
        """Return the attempt number, by default the latest, and its log if it has started."""
        with self._database.read() as uow:
            uow.jobs.get(job_id)
            attempts = uow.attempts.list_for_job(job_id)
            wanted = attempt_number or len(attempts)
            attempt = next((a for a in attempts if a.attempt_number == wanted), None)
            if attempt is None:
                if attempt_number is None:
                    return 0, None  # The job has not been scheduled yet.
                raise NotFoundError("Attempt", str(attempt_number))
            logs = uow.logs.list_for_attempt(attempt.id)
        return wanted, next((log for log in logs if log.stream is stream), None)

    def cancel(self, job_id: str) -> Job:
        """Cancel a job, or request it if the job may already have a process."""
        with self._database.write() as uow:
            job = JobLifecycle(uow, now=self._clock()).request_cancellation(job_id)
        if job.status is JobStatus.CANCELLING and self._on_cancelling is not None:
            self._on_cancelling(job_id)
        _log.info("job.cancel_accepted", job_id=job_id, status=job.status.value)
        return job

    def _check_policy(self, spec: JobSpec) -> None:
        problems: dict[str, str] = {}
        if spec.resources.vram_gb is None and not self._gpu.allow_unbounded_jobs:
            problems["resources.vram_gb"] = (
                "is required because this server does not accept jobs with unknown VRAM needs"
            )
        if spec.execution.retries > self._execution.max_retries:
            problems["execution.retries"] = f"must not exceed {self._execution.max_retries}"
        for name in spec.environment:
            if name in _MANAGED_VARIABLES or name.startswith(ENV_PREFIX):
                problems[f"environment.{name}"] = "is managed by GPUQueue and cannot be set"
        # Before looking at the directory, so that the answer reveals nothing about other places.
        try:
            path = Path(resolve_working_dir(spec.working_dir, self._allowed_working_dirs))
        except ValueError as exc:
            problems["working_dir"] = str(exc)
        else:
            if spec.working_dir is not None and not path.is_dir():
                problems["working_dir"] = "is not an existing directory"
            elif spec.working_dir is not None and not os.access(path, os.R_OK | os.X_OK):
                problems["working_dir"] = "is not accessible to the GPUQueue daemon"
        if problems:
            raise InvalidJobError(problems)

    def _apply_defaults(self, spec: JobSpec) -> JobSpec:
        """Record the limits in force now, so a later configuration change cannot alter the job."""
        requested = spec.execution
        execution = requested.model_copy(
            update={
                "timeout_seconds": requested.timeout_seconds
                or self._execution.default_timeout_seconds,
                "termination_grace_seconds": self._execution.termination_grace_seconds
                if requested.termination_grace_seconds is None
                else requested.termination_grace_seconds,
            }
        )
        return spec.model_copy(update={"execution": execution})


def _fingerprint(spec: JobSpec) -> str:
    """Identify a request, so that a reused idempotency key can be told from a repeated request."""
    canonical = json.dumps(spec.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _find_submitted(uow: UnitOfWork, key: str, fingerprint: str) -> Job | None:
    found = uow.jobs.find_by_idempotency_key(key)
    if found is None:
        return None
    job, original = found
    if original != fingerprint:
        raise IdempotencyKeyReusedError
    return job
