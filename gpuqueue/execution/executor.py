"""Running scheduled attempts as managed processes."""

import os
import signal
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Protocol

from gpuqueue.config import ExecutionConfig
from gpuqueue.core import JobLifecycle, Outcome, resolve_working_dir
from gpuqueue.database import Database, UnitOfWork
from gpuqueue.domain import Job, JobAttempt, JobStatus, LogStream
from gpuqueue.exceptions import DatabaseError, DispatchError, StaleStateError
from gpuqueue.execution.environment import build_environment
from gpuqueue.execution.log_capture import LogStore, LogWriter
from gpuqueue.execution.process_runner import ManagedProcess
from gpuqueue.execution.supervisor import Ending, ProcessSupervisor, StopReason, StopRequest
from gpuqueue.hardware.base import cuda_environment
from gpuqueue.logging import get_logger
from gpuqueue.metrics import RuntimeMetrics

_MAX_RETRY_DELAY_SECONDS: Final = 30.0

_log = get_logger("execution")


def _utc_now() -> datetime:
    return datetime.now(UTC)


class TokenIssuer(Protocol):
    """Provides the token with which an attempt reports its progress."""

    def issue(self, attempt_id: str) -> str: ...


@dataclass(frozen=True, slots=True)
class _Active:
    job_id: str
    request: StopRequest
    thread: threading.Thread


class ProcessExecutor:
    """Runs each attempt on its own supervising thread. Implements ``core.Dispatcher``."""

    def __init__(
        self,
        database: Database,
        *,
        logs: LogStore,
        config: ExecutionConfig,
        api_url: str,
        progress_tokens: TokenIssuer,
        allowed_working_dirs: Sequence[Path] = (),
        on_supervision_lost: Callable[[JobAttempt], None] | None = None,
        on_change: Callable[[], None] = lambda: None,
        gpu_environment: Callable[[Sequence[str]], Mapping[str, str]] = cuda_environment,
        ca_file: Path | None = None,
        metrics: RuntimeMetrics | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._database = database
        self._logs = logs
        self._config = config
        self._api_url = api_url
        self._progress_tokens = progress_tokens
        self._allowed_working_dirs = allowed_working_dirs
        self._on_supervision_lost = on_supervision_lost
        self._on_change = on_change
        """Called after an attempt's process has started or its end was recorded."""
        self._gpu_environment = gpu_environment
        self._ca_file = ca_file
        """Certificates that programs need to reach ``api_url``, if not the system's."""
        self._metrics = metrics or RuntimeMetrics()
        self._clock = clock
        self._lock = threading.Lock()
        self._stopping = False
        # By attempt, because a retry can start before the previous attempt's thread has ended.
        self._active: dict[str, _Active] = {}

    def start(self) -> None:
        """Nothing to start: threads are created per attempt."""

    def dispatch(self, job: Job, attempt: JobAttempt) -> None:
        with self._lock:
            if self._stopping:
                raise DispatchError("The daemon is shutting down.")
            request = StopRequest()
            thread = threading.Thread(
                target=self._run,
                args=(job, attempt, request),
                name=f"attempt-{attempt.id}",
                daemon=True,
            )
            self._active[attempt.id] = _Active(job.id, request, thread)
            try:
                thread.start()
            except RuntimeError as exc:
                del self._active[attempt.id]
                request.close()
                raise DispatchError("No thread is available to run the job.") from exc

    def request_cancellation(self, job_id: str) -> None:
        """Stop the job's process. Call after committing ``CANCELLING``.

        A job that is not running here needs nothing: its launch checks the status first.
        """
        with self._lock:
            requests = [entry.request for entry in self._active.values() if entry.job_id == job_id]
        for request in requests:
            request(StopReason.CANCELLED)

    def active_count(self) -> int:
        with self._lock:
            return len(self._active)

    def stop(self) -> None:
        """Terminate every process and wait for confirmation, within a bounded time.

        Output is captured through pipes to this process, so workloads cannot outlive it.
        """
        grace = self._config.termination_grace_seconds
        with self._lock:
            self._stopping = True
            active = list(self._active.values())
        for entry in active:
            entry.request(StopReason.SHUTDOWN, max_grace_seconds=grace)
        deadline = time.monotonic() + grace + 10
        for entry in active:
            entry.thread.join(max(deadline - time.monotonic(), 0))
        if remaining := self.active_count():
            _log.error("execution.stop_incomplete", remaining=remaining)

    def _run(self, job: Job, attempt: JobAttempt, request: StopRequest) -> None:
        try:
            self._execute(job, attempt, request)
        except Exception:
            # The attempt keeps its reservation, because its process may still exist.
            _log.exception("attempt.supervision_failed", job_id=job.id, attempt_id=attempt.id)
            if self._on_supervision_lost is not None:
                self._on_supervision_lost(attempt)
        finally:
            with self._lock:
                self._active.pop(attempt.id, None)
            request.close()

    def _execute(self, job: Job, attempt: JobAttempt, request: StopRequest) -> None:
        problem: Exception | None = None
        try:
            gpu_environment = dict(self._gpu_environment(attempt.gpu_uuids))
        except Exception as exc:  # It can come from a plugin, which may do anything.
            problem, gpu_environment = exc, {}
        environment = build_environment(
            job,
            attempt,
            inherited=os.environ,
            also_inherit=self._config.inherited_environment,
            progress_url=f"{self._api_url}/jobs/{job.id}/progress",
            progress_token=self._progress_tokens.issue(attempt.id),
            gpu_environment=gpu_environment,
            ca_file=self._ca_file,
        )
        directory = f"{job.id}/{attempt.attempt_number}"
        paths = {stream: f"{directory}/{stream.value}" for stream in LogStream}

        def begin(uow: UnitOfWork) -> dict[LogStream, str] | None:
            try:
                JobLifecycle(uow, now=self._clock()).advance(
                    job.id,
                    expected=JobStatus.SCHEDULED,
                    target=JobStatus.STARTING,
                    # Names only: values can be secret.
                    payload={"environment_variables": sorted(environment)},
                )
            except StaleStateError:
                return None
            now = self._clock()
            return {
                stream: uow.logs.create(attempt.id, stream, file_path=path, now=now).id
                for stream, path in paths.items()
            }

        log_ids = self._persist(begin)
        if log_ids is None:
            # Cancelled before launch, so there never was a process.
            self._conclude(job, attempt, JobStatus.FAILED, Outcome(), retry=False)
            return

        writers: dict[LogStream, LogWriter] = {}
        try:
            if problem is not None:
                raise ValueError(f"the GPU backend cannot select its GPUs: {problem}")
            for stream, path in paths.items():
                writers[stream] = self._logs.create(path)
            process = ManagedProcess(
                job.spec.command,
                # Checked again, because links may have changed since the job was submitted.
                cwd=resolve_working_dir(job.spec.working_dir, self._allowed_working_dirs),
                env=environment,
            )
        except (OSError, ValueError) as exc:
            for writer in writers.values():
                writer.close()
            self._conclude(
                job,
                attempt,
                JobStatus.FAILED,
                Outcome(
                    termination_reason="launch_failed",
                    error_message=f"The process could not be started: {exc}.",
                ),
                # Trying the same command again would fail the same way.
                retry=False,
            )
            return

        launched = time.monotonic()
        try:
            ending = self._supervise(job, attempt, process, writers, request)
        except BaseException:
            process.abandon()
            for writer in writers.values():
                writer.close()
            raise
        sizes = {log_ids[stream]: writer.total_bytes for stream, writer in writers.items()}
        for writer in writers.values():
            writer.close()
        status, outcome = _describe(ending, job)
        self._conclude(
            job,
            attempt,
            status,
            outcome,
            retry=ending.stop_reason is not StopReason.SHUTDOWN or self._config.retry_interrupted,
            log_sizes=sizes,
            seconds=time.monotonic() - launched,
        )

    def _supervise(
        self,
        job: Job,
        attempt: JobAttempt,
        process: ManagedProcess,
        writers: dict[LogStream, LogWriter],
        request: StopRequest,
    ) -> Ending:
        """Run the process to its end."""
        execution = job.spec.execution
        grace = execution.termination_grace_seconds
        supervisor = ProcessSupervisor(
            process,
            stdout=writers[LogStream.STDOUT],
            stderr=writers[LogStream.STDERR],
            stop_request=request,
            timeout_seconds=execution.timeout_seconds or self._config.default_timeout_seconds,
            grace_seconds=self._config.termination_grace_seconds if grace is None else grace,
        )
        try:
            self._record_running(job, attempt, process)
        except Exception:
            _log.exception("attempt.record_failed", job_id=job.id, attempt_id=attempt.id)
            request(StopReason.NOT_RECORDED, max_grace_seconds=0)
        return supervisor.run()

    def _record_running(self, job: Job, attempt: JobAttempt, process: ManagedProcess) -> None:
        with self._database.write() as uow:
            now = self._clock()
            uow.attempts.record_process(
                attempt.id,
                pid=process.pid,
                pgid=process.pid,
                process_start_identity=process.start_identity,
                now=now,
            )
            # If cancelled meanwhile, whoever did that also asks this attempt to stop.
            if uow.jobs.get(job.id).status is not JobStatus.CANCELLING:
                JobLifecycle(uow, now=now).advance(
                    job.id,
                    expected=JobStatus.STARTING,
                    target=JobStatus.RUNNING,
                    payload={"pid": process.pid},
                )
        _log.info(
            "job.started",
            job_id=job.id,
            attempt_id=attempt.id,
            gpu_uuids=attempt.gpu_uuids,
            pid=process.pid,
        )
        self._on_change()

    def _conclude(
        self,
        job: Job,
        attempt: JobAttempt,
        status: JobStatus,
        outcome: Outcome,
        *,
        retry: bool,
        log_sizes: dict[str, int] | None = None,
        seconds: float | None = None,
    ) -> None:
        """Record the end of an attempt whose process, if any, is confirmed gone."""

        def finish(uow: UnitOfWork) -> JobAttempt:
            for log_id, size in (log_sizes or {}).items():
                uow.logs.set_size(log_id, size_bytes=size)
            JobLifecycle(uow, now=self._clock()).conclude(
                job.id,
                target=status,
                outcome=outcome,
                retry_delay=self._config.retry_delay if retry else None,
            )
            return uow.attempts.get(attempt.id)

        final = self._persist(finish)
        self._metrics.attempt_finished(final.status, seconds=seconds)
        _log.info(
            "attempt.finished",
            job_id=job.id,
            attempt_id=attempt.id,
            gpu_uuids=attempt.gpu_uuids,
            status=final.status.value,
            exit_code=outcome.exit_code,
            termination_reason=final.termination_reason,
        )
        self._on_change()

    def _persist[T](self, operation: Callable[[UnitOfWork], T]) -> T:
        """Run a transaction, retrying for as long as the database is failing.

        Giving up would leave the GPU reserved for a process that no longer exists.
        """
        delay = 0.1
        while True:
            try:
                with self._database.write() as uow:
                    return operation(uow)
            except DatabaseError as exc:
                _log.error("execution.persist_failed", error_code=exc.code, error=exc.message)
            time.sleep(delay)
            delay = min(delay * 2, _MAX_RETRY_DELAY_SECONDS)


def _describe(ending: Ending, job: Job) -> tuple[JobStatus, Outcome]:
    """Translate how the process ended. Cancellation is decided by ``conclude``."""
    code = ending.exit_code
    match ending.stop_reason:
        case StopReason.TIMEOUT:
            limit = job.spec.execution.timeout_seconds
            status, reason = JobStatus.TIMED_OUT, "timeout"
            message: str | None = f"The job exceeded its timeout of {limit} seconds."
        case StopReason.NOT_RECORDED:
            status, reason = JobStatus.FAILED, "start_not_recorded"
            message = "The process was stopped because its start could not be recorded."
        case StopReason.SHUTDOWN:
            status, reason = JobStatus.INTERRUPTED, "daemon_shutdown"
            message = "The daemon shut down while the job was running."
        case _ if code == 0:
            status, reason, message = JobStatus.COMPLETED, "exited", None
        case _ if code < 0:
            try:
                name = signal.Signals(-code).name
            except ValueError:
                name = f"signal {-code}"
            status, reason = JobStatus.FAILED, "signalled"
            message = f"The process was killed by {name}."
        case _:
            status, reason = JobStatus.FAILED, "exited"
            message = f"The process exited with code {code}."
    return status, Outcome(exit_code=code, termination_reason=reason, error_message=message)
