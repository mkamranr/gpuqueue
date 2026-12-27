"""The worker: runs a daemon's jobs on another machine.

It is a small daemon of its own, without an API or a scheduler. It copies each attempt that it is
told to run into a private database, under the same IDs. From there, the code that runs, supervises,
and recovers jobs for the daemon does the same here.
"""

import hashlib
import os
import platform
import signal
import socket
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from gpuqueue import __version__
from gpuqueue.config import DatabaseConfig, Settings
from gpuqueue.constants import API_PREFIX
from gpuqueue.core import JobLifecycle, Outcome
from gpuqueue.database import Database, UnitOfWork
from gpuqueue.domain import Job, JobAttempt, JobSpec, JobStatus, LogStream, WorkerCapabilities
from gpuqueue.exceptions import (
    ConfigurationError,
    DispatchError,
    DomainError,
    GPUQueueError,
    WorkerElsewhereError,
    WorkerReplacedError,
)
from gpuqueue.execution import AttemptRecovery, LogStore, ProcessExecutor, UsageRecorder
from gpuqueue.hardware.base import HardwareProvider
from gpuqueue.hardware.discovery import DeviceRegistry
from gpuqueue.locks import exclusive_lock
from gpuqueue.logging import get_logger
from gpuqueue.telemetry import HardwareSnapshot, TelemetryCollector
from gpuqueue.workers.client import DaemonClient, DaemonRefusedError, DaemonUnreachableError
from gpuqueue.workers.protocol import (
    MAX_LOG_CHUNK_BYTES,
    PROTOCOL_VERSION,
    Assignment,
    AttemptReport,
    EndReport,
    GPUReport,
    SyncRequest,
    SyncResponse,
    TelemetryReport,
)

_IDLE_SYNC_SECONDS: Final = 5.0
"""How long to wait at most. Usually a telemetry sample or a job causes the next request sooner."""
_FIRST_DELAY_SECONDS: Final = 0.5
_MAX_DELAY_SECONDS: Final = 15.0
_LOG_INTERVAL_SECONDS: Final = 1.0
_LOG_PATIENCE_SECONDS: Final = 60.0
"""How long the end of a job is held back because the daemon will not take its output."""
_FAREWELL_SECONDS: Final = 10.0
_MAX_TEXT: Final = 2000

_log = get_logger("worker")


class _GivenTokens:
    """The progress tokens that the daemon issued."""

    def __init__(self) -> None:
        self._tokens: dict[str, str] = {}

    def set(self, attempt_id: str, token: str) -> None:
        self._tokens[attempt_id] = token

    def issue(self, attempt_id: str) -> str:
        # Only needed once, when the process is launched.
        return self._tokens.pop(attempt_id)


class LogShipper:
    """Sends output to the daemon as it appears, continuing where the daemon says it stopped."""

    def __init__(
        self,
        database: Database,
        logs: LogStore,
        client: DaemonClient,
        *,
        on_complete: Callable[[], None],
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._database = database
        self._logs = logs
        self._client = client
        self._on_complete = on_complete
        self._monotonic = monotonic
        self._running = threading.Lock()
        self._sent: dict[tuple[str, LogStream], int] = {}
        self._failing_since: dict[str, float] = {}
        self._complete: frozenset[str] = frozenset()

    def is_complete(self, attempt_id: str) -> bool:
        """Whether nothing more of an attempt that has ended will be sent."""
        return attempt_id in self._complete

    def ship_once(self) -> None:
        with self._running:
            with self._database.read() as uow:
                attempts = _attempts(uow)
                paths = {
                    (attempt.id, log.stream): log.file_path
                    for _, attempt in attempts
                    for log in uow.logs.list_for_attempt(attempt.id)
                }
            for _, attempt in attempts:
                if attempt.id not in self._complete:
                    self._ship(attempt, paths)
            present = {attempt.id for _, attempt in attempts}
            self._sent = {key: value for key, value in self._sent.items() if key[0] in present}
            self._complete &= present

    def _ship(self, attempt: JobAttempt, paths: dict[tuple[str, LogStream], str]) -> None:
        try:
            finished = [
                self._ship_stream(attempt.id, stream, path)
                for (attempt_id, stream), path in paths.items()
                if attempt_id == attempt.id
            ]
        except DaemonUnreachableError:
            return  # The end of the job cannot be reported now either.
        except DaemonRefusedError as exc:
            if not attempt.status.is_terminal:
                return
            since = self._failing_since.setdefault(attempt.id, self._monotonic())
            unwanted = exc.status in (404, 409)
            if not unwanted and self._monotonic() - since < _LOG_PATIENCE_SECONDS:
                return
            if not unwanted:
                _log.error("log.incomplete", attempt_id=attempt.id, error=exc.message)
            finished = []
        if attempt.status.is_terminal and all(finished):
            self._failing_since.pop(attempt.id, None)
            self._complete |= {attempt.id}
            self._on_complete()

    def _ship_stream(self, attempt_id: str, stream: LogStream, path: str) -> bool:
        """Send what is new and return whether the daemon then has everything."""
        key = (attempt_id, stream)
        if key not in self._sent:
            # After a restart, only the daemon knows.
            self._sent[key] = self._client.send_log(attempt_id, stream, offset=0, data=b"")
        while True:
            position = self._sent[key]
            offset, data, _ = self._logs.read_bytes(
                path, offset=position, limit=MAX_LOG_CHUNK_BYTES
            )
            if not data:
                return True
            self._sent[key] = self._client.send_log(attempt_id, stream, offset=offset, data=data)
            if self._sent[key] <= position:
                raise DaemonRefusedError(
                    "The daemon does not store the output.", status=500, error_code="LOG_STUCK"
                )


class WorkerAgent:
    """Keeps in touch with the daemon and does what it says."""

    def __init__(
        self,
        settings: Settings,
        database: Database,
        client: DaemonClient,
        *,
        provider: HardwareProvider,
        logs: LogStore,
        machine_id: str,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._database = database
        self._client = client
        self._logs = logs
        self._machine_id = machine_id
        self._clock = clock
        self._monotonic = monotonic
        self._session = str(uuid.uuid4())
        self._sequence = 0
        self._accepted: dict[str, Assignment] = {}
        self._refused: dict[str, str] = {}
        self._tokens = _GivenTokens()
        self._wake = threading.Event()
        self._ship = threading.Event()
        self._stop = threading.Event()
        self._usage = UsageRecorder(database)
        self._capabilities = _capabilities()
        self._shipper = LogShipper(database, logs, client, on_complete=self._wake.set)
        self._recovery = AttemptRecovery(database, config=settings.execution)
        self._telemetry = TelemetryCollector(
            provider,
            DeviceRegistry(database),
            settings.gpu,
            on_sample=self._on_sample,
            monotonic=monotonic,
        )
        self._executor = ProcessExecutor(
            database,
            logs=logs,
            config=settings.execution,
            api_url=client.endpoint + API_PREFIX,
            progress_tokens=self._tokens,
            allowed_working_dirs=settings.security.allowed_working_dirs,
            on_supervision_lost=self._recovery.watch,
            on_change=self._on_change,
            gpu_environment=provider.job_environment,
            ca_file=settings.worker.ca_file,
        )
        self._shipping = threading.Thread(target=self._ship_logs, name="log_shipper", daemon=True)

    def request_stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def run(self) -> None:
        """Work until asked to stop. Raises if the daemon says that this must not go on."""
        self._recovery.start()
        self._telemetry.start()
        self._shipping.start()
        try:
            self._keep_in_touch()
        finally:
            self._shut_down()

    def _on_sample(self, snapshot: HardwareSnapshot) -> None:
        self._usage.record(snapshot)
        self._wake.set()

    def _on_change(self) -> None:
        self._wake.set()
        self._ship.set()

    def _ship_logs(self) -> None:
        while not self._stop.is_set():
            self._ship.clear()
            try:
                self._shipper.ship_once()
            except Exception:
                _log.exception("worker.log_shipping_failed")
            self._ship.wait(_LOG_INTERVAL_SECONDS)

    def _keep_in_touch(self) -> None:
        failures, connected = 0, False
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self.sync_once()
            except GPUQueueError as exc:
                if isinstance(exc, DaemonRefusedError):
                    _raise_if_final(exc)
                if connected or failures == 0:
                    # Once, not with every attempt. Jobs carry on meanwhile.
                    _log.warning("worker.disconnected", error=exc.message)
                failures, connected = failures + 1, False
                delay = _FIRST_DELAY_SECONDS * 2 ** min(failures - 1, 10)
                self._stop.wait(min(delay, _MAX_DELAY_SECONDS))
                continue
            if not connected:
                _log.info("worker.connected", endpoint=self._client.endpoint)
            failures, connected = 0, True
            self._wake.wait(_IDLE_SYNC_SECONDS)

    def _shut_down(self) -> None:
        """Stop the jobs, as a daemon does, and tell the daemon what became of them."""
        self._stop.set()
        self._ship.set()
        self._accepted.clear()
        self._executor.stop()
        self._shipping.join(5)
        deadline = self._monotonic() + _FAREWELL_SECONDS
        while self._monotonic() < deadline:
            try:
                self._shipper.ship_once()
                self.sync_once(leaving=True)
                with self._database.read() as uow:
                    if not any(attempt.status.is_terminal for _, attempt in _attempts(uow)):
                        break  # Whatever is left still has processes, or was never here.
            except GPUQueueError as exc:
                # It hears about it when the worker is started again.
                _log.warning("worker.farewell_failed", error=exc.message)
                break
            time.sleep(0.2)
        self._recovery.stop()
        self._telemetry.stop()

    # Talking to the daemon

    def sync_once(self, *, leaving: bool = False) -> None:
        """Report everything, and do what the answer says."""
        self._sequence += 1
        response = self._client.sync(self._describe(leaving=leaving))
        self._obey(response, leaving=leaving)

    def _describe(self, *, leaving: bool) -> SyncRequest:
        with self._database.read() as uow:
            attempts = [self._describe_attempt(uow, attempt) for _, attempt in _attempts(uow)]
        return SyncRequest(
            protocol=PROTOCOL_VERSION,
            session=self._session,
            sequence=self._sequence,
            machine_id=self._machine_id,
            capabilities=self._capabilities,
            telemetry=self._describe_hardware(),
            accepted=tuple(self._accepted),
            refused=dict(self._refused),
            attempts=tuple(attempts),
            leaving=leaving,
        )

    def _describe_attempt(self, uow: UnitOfWork, attempt: JobAttempt) -> AttemptReport:
        ended = None
        if attempt.status.is_terminal and self._shipper.is_complete(attempt.id):
            status = attempt.status.value
            ended = EndReport(
                # A pause is asked for by the daemon, so this side never sees one.
                status=status if status in _END_STATUSES else "INTERRUPTED",
                ago=self._ago(attempt.finished_at),
                exit_code=attempt.exit_code,
                termination_reason=attempt.termination_reason,
                error_message=_shorten(attempt.error_message),
            )
        return AttemptReport(
            attempt_id=attempt.id,
            pid=attempt.pid,
            process_start_identity=attempt.process_start_identity,
            started_ago=None if attempt.started_at is None else self._ago(attempt.started_at),
            peak_memory_mb={
                item.gpu_uuid: item.peak_memory_mb
                for item in uow.reservations.list_for_attempt(attempt.id)
                if item.peak_memory_mb is not None
            },
            ended=ended,
        )

    def _describe_hardware(self) -> TelemetryReport | None:
        snapshot = self._telemetry.state().snapshot
        if snapshot is None:
            return None
        return TelemetryReport(
            sampled_ago=self._telemetry.sample_age() or 0,
            driver_version=snapshot.driver_version,
            backend_error=_shorten(snapshot.backend_error),
            problems=tuple(problem[:_MAX_TEXT] for problem in snapshot.problems),
            gpus=tuple(
                GPUReport(
                    uuid=item.device.uuid,
                    index=item.device.index,
                    name=item.device.name,
                    total_memory_mb=item.device.total_memory_mb,
                    error=_shorten(item.error),
                    **(
                        {}
                        if item.metrics is None
                        else {
                            name: getattr(item.metrics, name)
                            for name in (
                                "used_memory_mb",
                                "free_memory_mb",
                                "gpu_utilization_percent",
                                "memory_utilization_percent",
                                "temperature_celsius",
                                "power_watts",
                            )
                        }
                    ),
                )
                for item in snapshot.devices
            ),
        )

    def _ago(self, moment: datetime | None) -> float:
        return 0 if moment is None else max((self._clock() - moment).total_seconds(), 0)

    # Doing what the daemon says

    def _obey(self, response: SyncResponse, *, leaving: bool) -> None:
        for attempt_id in response.forget:
            self._accepted.pop(attempt_id, None)
            self._refused.pop(attempt_id, None)
            self._guard(attempt_id, partial(self._forget, attempt_id))
        for item in response.adopt:
            self._guard(item.attempt_id, partial(self._adopt, item))
        for attempt_id in response.stop:
            self._guard(attempt_id, partial(self._cancel, attempt_id))
        if leaving:
            return
        for attempt_id in response.start:
            assignment = self._accepted.pop(attempt_id, None)
            if assignment is not None:
                self._launch(assignment)
        for item in response.offers:
            self._consider(item)
        if response.start or response.offers:
            self._wake.set()  # Tell the daemon at once.

    def _guard(self, attempt_id: str, action: Callable[[], None]) -> None:
        """Do one thing without letting its failure affect the others. It is asked for again."""
        try:
            action()
        except Exception:
            _log.exception("worker.action_failed", attempt_id=attempt_id)

    def _consider(self, item: Assignment) -> None:
        """Get ready to start an attempt, or say why it cannot run here."""
        try:
            JobSpec.model_validate(item.spec)
        except ValidationError:
            self._refused[item.attempt_id] = (
                "it does not understand the request. GPUQueue may be older there."
            )
            return
        self._accepted[item.attempt_id] = item

    def _launch(self, item: Assignment) -> None:
        try:
            with self._database.write() as uow:
                job, attempt = self._copy(uow, item)
        except (GPUQueueError, ValidationError) as exc:
            reason = exc.message if isinstance(exc, GPUQueueError) else "invalid request"
            _log.error("attempt.refused", attempt_id=item.attempt_id, error=reason)
            self._refused[item.attempt_id] = reason[:_MAX_TEXT]
            return
        self._tokens.set(attempt.id, item.progress_token)
        try:
            self._executor.dispatch(job, attempt)
        except DispatchError as exc:
            with self._database.write() as uow:
                JobLifecycle(uow, now=self._clock()).conclude(
                    job.id,
                    target=JobStatus.FAILED,
                    outcome=Outcome(
                        termination_reason="dispatch_failed", error_message=exc.message
                    ),
                    retry_delay=None,
                )

    def _copy(self, uow: UnitOfWork, item: Assignment) -> tuple[Job, JobAttempt]:
        """Copy an attempt into this worker's own database, in ``SCHEDULED``."""
        spec = JobSpec.model_validate(item.spec)
        # The daemon decides about retries, and about pausing, which its programs ask it directly.
        execution = spec.execution.model_copy(update={"retries": 0})
        lifecycle = JobLifecycle(uow, now=self._clock())
        job = lifecycle.submit(spec.model_copy(update={"execution": execution}), job_id=item.job_id)
        return lifecycle.schedule(
            job.id, expected=job.status, gpu_uuids=item.gpu_uuids, attempt_id=item.attempt_id
        )

    def _adopt(self, item: Assignment) -> None:
        """Find out what became of an attempt that this worker started but has no record of."""
        now = self._clock()
        started_at = now - timedelta(seconds=min(item.started_ago or 0, 1e9))
        with self._database.write() as uow:
            job, attempt = self._copy(uow, item)
            lifecycle = JobLifecycle(uow, now=now)
            lifecycle.advance(job.id, expected=JobStatus.SCHEDULED, target=JobStatus.STARTING)
            if item.pid is not None:
                uow.attempts.record_process(
                    attempt.id,
                    pid=item.pid,
                    pgid=item.pid,
                    process_start_identity=item.process_start_identity,
                    now=started_at,
                )
                lifecycle.advance(job.id, expected=JobStatus.STARTING, target=JobStatus.RUNNING)
        _log.warning("attempt.adopted", job_id=item.job_id, attempt_id=item.attempt_id)
        self._recovery.watch(attempt)

    def _cancel(self, attempt_id: str) -> None:
        with self._database.write() as uow:
            attempt = _find(uow, attempt_id)
            if attempt is None or attempt.status.is_terminal:
                return
            job = uow.jobs.get(attempt.job_id)
            if job.status is not JobStatus.CANCELLING:
                JobLifecycle(uow, now=self._clock()).request_cancellation(job.id)
        self._executor.request_cancellation(attempt.job_id)

    def _forget(self, attempt_id: str) -> None:
        with self._database.read() as uow:
            attempt = _find(uow, attempt_id)
            if attempt is None:
                return
            paths = [log.file_path for log in uow.logs.list_for_attempt(attempt_id)]
        if not attempt.status.is_terminal:
            raise DomainError(f"Attempt '{attempt_id}' has not ended.")
        for path in paths:
            self._logs.delete(path)
        with self._database.write() as uow:
            uow.jobs.delete(attempt.job_id)


_END_STATUSES: Final = frozenset({"COMPLETED", "FAILED", "TIMED_OUT", "INTERRUPTED", "CANCELLED"})


def _attempts(uow: UnitOfWork) -> list[tuple[Job, JobAttempt]]:
    """Return everything that this worker has not been told to forget."""
    return [
        (job, attempt)
        for job in uow.jobs.list_by_status(tuple(JobStatus))
        if (attempt := uow.attempts.latest_for_job(job.id)) is not None
    ]


def _find(uow: UnitOfWork, attempt_id: str) -> JobAttempt | None:
    return next((item for _, item in _attempts(uow) if item.id == attempt_id), None)


def _shorten(text: str | None) -> str | None:
    return None if text is None else text[:_MAX_TEXT]


def _raise_if_final(exc: DaemonRefusedError) -> None:
    """Give up if trying again could not help, or would do harm."""
    if exc.error_code in (WorkerReplacedError.code, WorkerElsewhereError.code):
        raise ConfigurationError(exc.message) from None


def _capabilities() -> WorkerCapabilities:
    memory_mb = None
    with suppress(OSError, ValueError):
        memory_mb = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 1024**2
    return WorkerCapabilities(
        version=__version__,
        hostname=socket.gethostname()[:255],
        platform=platform.platform()[:255],
        python_version=platform.python_version(),
        cpu_count=os.cpu_count(),
        memory_mb=memory_mb or None,
    )


def read_machine_id(database: Database) -> str:
    """Identify this machine, without revealing the identifier that other programs use.

    Without one, as in many containers, the worker's own data identifies it.
    """
    try:
        machine = Path("/etc/machine-id").read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        machine = ""
    if not machine:
        with database.write() as uow:
            machine = uow.settings.all().get("machine_id") or str(uuid.uuid4())
            uow.settings.set("machine_id", machine, now=datetime.now(UTC))
    # Copied virtual machines often share the identifier, but not the name.
    return hashlib.sha256(f"gpuqueue:{machine}:{socket.gethostname()}".encode()).hexdigest()


def run_worker(settings: Settings, client: DaemonClient, provider: HardwareProvider) -> None:
    """Run in the foreground until signalled."""
    directory = settings.worker.state_directory
    config = DatabaseConfig(url=f"sqlite:///{directory}/worker.db")
    database = Database(config)
    try:
        with exclusive_lock(config.path, owner="GPUQueue worker"):
            database.migrate()
            if os.geteuid() == 0:
                _log.warning("security.running_as_root")
            agent = WorkerAgent(
                settings,
                database,
                client,
                provider=provider,
                logs=LogStore(
                    directory / "logs",
                    max_bytes=settings.execution.max_log_size_mb * 1024 * 1024,
                ),
                machine_id=read_machine_id(database),
            )
            for signum in (signal.SIGINT, signal.SIGTERM):
                signal.signal(signum, lambda *_: agent.request_stop())
            _log.info("worker.starting", version=__version__, endpoint=client.endpoint)
            agent.run()
    finally:
        database.dispose()
