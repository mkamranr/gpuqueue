"""Attempts that no supervisor watches, usually because an earlier daemon crashed."""

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from signal import SIGKILL, SIGTERM
from typing import Final

from gpuqueue.config import ExecutionConfig
from gpuqueue.core import JobLifecycle, Outcome
from gpuqueue.database import Database
from gpuqueue.domain import Job, JobAttempt, JobStatus
from gpuqueue.execution.environment import ATTEMPT_VARIABLE
from gpuqueue.execution.proc import (
    ProcessInfo,
    boot_id,
    live_processes_with_variable,
    live_session_members,
    start_identity,
)
from gpuqueue.execution.process_runner import signal_process
from gpuqueue.logging import get_logger
from gpuqueue.metrics import RuntimeMetrics
from gpuqueue.periodic import PeriodicThread

_INTERVAL_SECONDS: Final = 1.0

_log = get_logger("recovery")


@dataclass(frozen=True, slots=True)
class _Survivors:
    ours: list[ProcessInfo]
    """Certain to belong to the attempt, so they may be signalled."""
    doubtful: list[ProcessInfo]
    """In a session of the right number that might be a later one. Never signalled."""

    def pids(self) -> list[int]:
        return sorted(info.pid for info in self.ours + self.doubtful)


@dataclass(slots=True)
class _Watched:
    reported: bool = False
    timed_out: bool = False
    kill_at: float | None = None
    """Set once the processes have been asked to terminate."""


class AttemptRecovery:
    """Settles unsupervised attempts once their processes are gone.

    Until then an attempt keeps its GPU, because the processes may be using it. They are left
    alone unless the job is cancelled or exceeds its timeout.
    """

    def __init__(
        self,
        database: Database,
        *,
        config: ExecutionConfig,
        metrics: RuntimeMetrics | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._database = database
        self._config = config
        self._metrics = metrics or RuntimeMetrics()
        self._clock = clock
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._watched: dict[str, _Watched] = {}
        self._thread = PeriodicThread(
            "recovery", self.check_once, interval_seconds=_INTERVAL_SECONDS
        )

    def start(self) -> None:
        """Take over every unfinished attempt on this machine.

        Call this before scheduling, holding the lock.
        """
        with self._database.read() as uow:
            attempts = [item for item in uow.attempts.list_in_progress() if item.worker is None]
        for attempt in attempts:
            self.watch(attempt)
        # Here rather than on the thread, so that what is certainly free can be used at once.
        self.check_once()
        self._thread.start()

    def stop(self) -> None:
        self._thread.stop(timeout_seconds=5)

    def watch(self, attempt: JobAttempt) -> None:
        with self._lock:
            self._watched.setdefault(attempt.id, _Watched())

    def check_once(self) -> None:
        with self._lock:
            watched = dict(self._watched)
        for attempt_id, state in watched.items():
            try:
                done = self._check(attempt_id, state)
            except Exception:
                # Keep the others going; this one is tried again.
                _log.exception("recovery.check_failed", attempt_id=attempt_id)
                continue
            if done:
                with self._lock:
                    del self._watched[attempt_id]
        with self._lock:
            self._metrics.set_surviving_attempts(len(self._watched))

    def _check(self, attempt_id: str, state: _Watched) -> bool:
        """Return whether the attempt is settled."""
        with self._database.read() as uow:
            attempt = uow.attempts.get(attempt_id)
            job = uow.jobs.get(attempt.job_id)
        if attempt.status.is_terminal:
            return True
        survivors = _find_survivors(attempt)
        pids = survivors.pids()
        if not pids:
            self._settle(job, attempt, state)
            return True
        if not state.reported:
            state.reported = True
            _log.warning(
                "recovery.processes_survive",
                job_id=job.id,
                attempt_id=attempt.id,
                gpu_uuids=attempt.gpu_uuids,
                pids=pids,
            )
        limit = job.spec.execution.timeout_seconds or self._config.default_timeout_seconds
        if (
            job.status in (JobStatus.RUNNING, JobStatus.PAUSING)
            and attempt.started_at is not None
            and self._clock() >= attempt.started_at + timedelta(seconds=limit)
        ):
            state.timed_out = True
        if state.timed_out or job.status is JobStatus.CANCELLING:
            self._terminate(job, attempt, state, survivors)
        return False

    def _terminate(
        self, job: Job, attempt: JobAttempt, state: _Watched, survivors: _Survivors
    ) -> None:
        """Ask the processes to end, and insist once the grace period is over."""
        now = self._monotonic()
        if state.kill_at is None:
            grace = job.spec.execution.termination_grace_seconds
            state.kill_at = now + (
                self._config.termination_grace_seconds if grace is None else grace
            )
            signum = SIGTERM
            _log.warning(
                "recovery.terminating",
                job_id=job.id,
                attempt_id=attempt.id,
                pids=[info.pid for info in survivors.ours],
                left_alone=[info.pid for info in survivors.doubtful],
            )
        elif now >= state.kill_at:
            signum = SIGKILL
        else:
            return
        for process in survivors.ours:
            signal_process(process, signum)

    def _settle(self, job: Job, attempt: JobAttempt, state: _Watched) -> None:
        if state.timed_out:
            target = JobStatus.TIMED_OUT
            limit = job.spec.execution.timeout_seconds
            outcome = Outcome(
                termination_reason="timeout",
                error_message=f"The job exceeded its timeout of {limit} seconds.",
            )
        else:
            target = JobStatus.INTERRUPTED
            outcome = Outcome(
                termination_reason="daemon_lost",
                error_message="The daemon stopped unexpectedly while the job was running.",
            )
        retry = state.timed_out or self._config.retry_interrupted
        with self._database.write() as uow:
            JobLifecycle(uow, now=self._clock()).conclude(
                job.id,
                target=target,
                outcome=outcome,
                retry_delay=self._config.retry_delay if retry else None,
            )
            final = uow.attempts.get(attempt.id)
        self._metrics.attempt_recovered()
        _log.warning(
            "recovery.attempt_settled",
            job_id=job.id,
            attempt_id=attempt.id,
            status=final.status.value,
        )


def _find_survivors(attempt: JobAttempt) -> _Survivors:
    identity = attempt.process_start_identity
    if identity is not None and not identity.startswith(f"{boot_id()}:"):
        return _Survivors([], [])  # The machine has restarted since.
    ours = {info.pid: info for info in live_processes_with_variable(ATTEMPT_VARIABLE, attempt.id)}
    ours.pop(os.getpid(), None)  # This daemon may itself have been started by such a job.
    doubtful: dict[int, ProcessInfo] = {}
    if attempt.pid is not None:
        # A process can overwrite its environment, so look at the session as well. If the leader's
        # PID now belongs to a different process, the original session must be gone. If the leader
        # is gone, the session is either the original or one of a process that had that PID later.
        current = start_identity(attempt.pid)
        if current is None or current == identity:
            members = {info.pid: info for info in live_session_members(attempt.pid)}
            if current is not None:
                ours |= members
            else:
                doubtful = {pid: info for pid, info in members.items() if pid not in ours}
    return _Survivors(list(ours.values()), list(doubtful.values()))
