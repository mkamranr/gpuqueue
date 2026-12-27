"""Sending attempts to the machine that has their GPUs."""

from typing import Protocol

from gpuqueue.core import Dispatcher
from gpuqueue.domain import Job, JobAttempt


class Runner(Dispatcher, Protocol):
    def request_cancellation(self, job_id: str) -> None: ...

    def active_count(self) -> int: ...


class FleetDispatcher:
    """Runs attempts here or on workers. Implements ``core.Dispatcher``."""

    def __init__(self, local: Runner, remote: Runner) -> None:
        self._local = local
        self._remote = remote

    def dispatch(self, job: Job, attempt: JobAttempt) -> None:
        (self._local if attempt.worker is None else self._remote).dispatch(job, attempt)

    def request_cancellation(self, job_id: str) -> None:
        # Whichever does not have the job ignores this.
        self._local.request_cancellation(job_id)
        self._remote.request_cancellation(job_id)

    def active_count(self) -> int:
        return self._local.active_count() + self._remote.active_count()
