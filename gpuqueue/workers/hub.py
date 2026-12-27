"""The daemon's side of its workers."""

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Final

from gpuqueue.config import Settings
from gpuqueue.core import JobLifecycle, Outcome, ProgressTokens
from gpuqueue.database import Database, UnitOfWork
from gpuqueue.domain import AttemptStatus, Job, JobAttempt, JobStatus, LogStream, Worker
from gpuqueue.exceptions import (
    ConflictError,
    DispatchError,
    NotFoundError,
    WorkerElsewhereError,
    WorkerIncompatibleError,
    WorkerReplacedError,
)
from gpuqueue.execution import LogStore
from gpuqueue.hardware.discovery import DeviceRegistry
from gpuqueue.hardware.models import DiscoveredGPU, GPUMetrics
from gpuqueue.logging import get_logger
from gpuqueue.metrics import RuntimeMetrics
from gpuqueue.periodic import PeriodicThread
from gpuqueue.telemetry import (
    DeviceSnapshot,
    Freshness,
    HardwareSnapshot,
    HistorySample,
    TelemetryHistory,
    TelemetryState,
    WorkerTelemetry,
)
from gpuqueue.workers.protocol import (
    PROTOCOL_VERSION,
    Assignment,
    AttemptReport,
    EndReport,
    SyncRequest,
    SyncResponse,
    TelemetryReport,
)

_CHECK_INTERVAL_SECONDS: Final = 1.0
_CONTACT_WRITE_SECONDS: Final = 30.0
_MAX_PEAK_MB: Final = 2**31 - 1

# A worker runs attempts with the daemon's own code, whose messages speak of the daemon.
_MESSAGES: Final = MappingProxyType(
    {
        "daemon_lost": ("worker_lost", "The worker '{}' stopped unexpectedly during the job."),
        "daemon_shutdown": ("worker_shutdown", "The worker '{}' was stopped during the job."),
    }
)

_MAYBE_UNSTARTED: Final = frozenset({AttemptStatus.SCHEDULED, AttemptStatus.CANCELLING})

_log = get_logger("workers")


@dataclass(slots=True)
class _Link:
    """What is known about a worker's connection. Lost when the daemon restarts."""

    name: str
    enabled: bool
    registry: DeviceRegistry
    lock: threading.Lock = field(default_factory=threading.Lock)
    session: str | None = None
    sequence: int = 0
    replaced: set[str] = field(default_factory=set)
    seen_at: float = 0
    """When it last made contact, or the daemon started."""
    connected: bool = False
    contact: tuple[float, object] | None = None
    """When, and what, was last written to the database about it."""
    telemetry: tuple[float, HardwareSnapshot] | None = None
    """Replaced as one object, so it can be read without the lock."""
    history: TelemetryHistory = field(default_factory=TelemetryHistory)


@dataclass(slots=True)
class _Reply:
    forget: list[str] = field(default_factory=list)
    adopt: list[Assignment] = field(default_factory=list)
    start: list[str] = field(default_factory=list)
    stop: list[str] = field(default_factory=list)
    offers: list[Assignment] = field(default_factory=list)

    def build(self) -> SyncResponse:
        return SyncResponse(
            forget=tuple(self.forget),
            adopt=tuple(self.adopt),
            start=tuple(self.start),
            stop=tuple(self.stop),
            offers=tuple(self.offers),
        )


class WorkerHub:
    """Answers workers and keeps the database in line with what they report.

    The database is the queue of work for a worker: an attempt assigned to it is offered until the
    worker accepts it. Only then does it become ``STARTING``, and only then may the worker launch
    it. So an attempt that is still ``SCHEDULED`` certainly has no process, and can be taken back
    from a worker that fell silent. A later one cannot. It keeps its GPU until the worker confirms
    that its processes are gone, or an operator removes the worker.
    """

    def __init__(
        self,
        database: Database,
        *,
        settings: Settings,
        logs: LogStore,
        progress_tokens: ProgressTokens,
        local_telemetry: Callable[[], TelemetryState],
        metrics: RuntimeMetrics | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._database = database
        self._execution = settings.execution
        self._max_age = settings.gpu.stale_telemetry_seconds
        self._timeout = settings.scheduler.worker_timeout_seconds
        self._logs = logs
        self._progress_tokens = progress_tokens
        self._local_telemetry = local_telemetry
        self._metrics = metrics or RuntimeMetrics()
        self._clock = clock
        self._monotonic = monotonic
        # Replaced rather than changed, so that readers need no lock.
        self._links: dict[str, _Link] = {}
        self._changing_links = threading.Lock()
        self._thread = PeriodicThread(
            "workers", self.check_once, interval_seconds=_CHECK_INTERVAL_SECONDS
        )
        with database.read() as uow:
            for worker in uow.workers.list():
                self.add(worker)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Stop looking for silent workers. Jobs on workers carry on without the daemon."""
        self._thread.stop(timeout_seconds=5)

    # Which workers there are

    def add(self, worker: Worker) -> None:
        link = _Link(
            worker.name,
            worker.enabled,
            DeviceRegistry(self._database, worker=worker.name, monotonic=self._monotonic),
            seen_at=self._monotonic(),
        )
        with self._changing_links:
            self._links = {**self._links, worker.name: link}

    def set_enabled(self, name: str, *, enabled: bool) -> None:
        self._link(name).enabled = enabled

    def remove(self, name: str, *, force: bool) -> None:
        """Forget a worker, ending what is assigned to it.

        An attempt that was started may still have processes. Only an operator can know that they
        are gone, so there must be none unless ``force`` says so.
        """
        link = self._link(name)
        with link.lock:
            with self._database.write() as uow:
                attempts = uow.attempts.list_in_progress(worker=name)
                if attempts and not force:
                    raise ConflictError(
                        f"{len(attempts)} job(s) are still assigned to worker '{name}'. Cancel "
                        "them or wait. If the machine is gone, or you made sure that nothing runs "
                        "on it any more, remove the worker by force.",
                        details={"name": name, "job_ids": [item.job_id for item in attempts]},
                    )
                for attempt in attempts:
                    self._conclude_lost(uow, attempt, name)
                uow.workers.remove(name)
            with self._changing_links:
                self._links = {key: item for key, item in self._links.items() if key != name}
        _log.warning("worker.removed", worker=name, ended_attempts=len(attempts))

    def _conclude_lost(self, uow: UnitOfWork, attempt: JobAttempt, name: str) -> None:
        JobLifecycle(uow, now=self._clock()).conclude(
            attempt.job_id,
            target=JobStatus.INTERRUPTED,
            outcome=Outcome(
                termination_reason="worker_removed",
                error_message=f"The worker '{name}' was removed during the job.",
            ),
            retry_delay=self._execution.retry_delay if self._execution.retry_interrupted else None,
        )

    def is_online(self, name: str) -> bool:
        link = self._links.get(name)
        return link is not None and link.connected

    def _link(self, name: str) -> _Link:
        try:
            return self._links[name]
        except KeyError:
            raise NotFoundError("Worker", name) from None

    # What the scheduler and people see

    def telemetry(self) -> tuple[WorkerTelemetry, ...]:
        """Return the state of every worker, by name. Never waits."""
        now = self._monotonic()
        return tuple(
            WorkerTelemetry(link.name, link.enabled, self._state(link, now))
            for link in sorted(self._links.values(), key=lambda link: link.name)
        )

    def fleet(self) -> TelemetryState:
        """Return the state of the daemon's own machine and of every worker."""
        local = self._local_telemetry()
        return TelemetryState(local.freshness, local.snapshot, self.telemetry())

    def history(self, worker: str, since: datetime) -> Sequence[HistorySample]:
        link = self._links.get(worker)
        return [] if link is None else link.history.since(since)

    def _state(self, link: _Link, now: float) -> TelemetryState:
        latest = link.telemetry
        if latest is None:
            return TelemetryState(Freshness.NONE, None)
        sampled, snapshot = latest
        fresh = link.connected and now - sampled <= self._max_age
        return TelemetryState(Freshness.FRESH if fresh else Freshness.STALE, snapshot)

    # Work for workers

    def dispatch(self, job: Job, attempt: JobAttempt) -> None:
        """Accept an attempt for a worker, which gets it with its next request."""
        if attempt.worker is None or attempt.worker not in self._links:
            raise DispatchError("The worker was removed.")

    def request_cancellation(self, job_id: str) -> None:
        """End an attempt at once if its worker was never told to start it.

        Otherwise the worker is told to stop it when it next asks.
        """
        with self._database.read() as uow:
            attempt = uow.attempts.latest_for_job(job_id)
        link = self._links.get(attempt.worker) if attempt and attempt.worker else None
        if attempt is None or link is None:
            return
        with link.lock, self._database.write() as uow:
            self._settle_unstarted(uow, attempt.id, reason=None)

    def active_count(self) -> int:
        with self._database.read() as uow:
            return sum(item.worker is not None for item in uow.attempts.list_in_progress())

    def check_once(self) -> None:
        """Notice silent workers, and take back what they were offered but did not accept."""
        for link in list(self._links.values()):
            with link.lock:
                if self._monotonic() - link.seen_at > self._timeout:
                    self._go_offline(link)
                    self._take_back(link)

    def _go_offline(self, link: _Link) -> None:
        if link.connected:
            _log.warning("worker.offline", worker=link.name)
        link.connected = False

    def _take_back(self, link: _Link) -> None:
        with self._database.read() as uow:
            attempts = uow.attempts.list_in_progress(worker=link.name)
        if all(item.status not in _MAYBE_UNSTARTED for item in attempts):
            return  # Nothing to write, which is the usual case.
        with self._database.write() as uow:
            for attempt in attempts:
                self._settle_unstarted(
                    uow, attempt.id, reason=f"The worker '{link.name}' did not respond."
                )

    def _settle_unstarted(self, uow: UnitOfWork, attempt_id: str, *, reason: str | None) -> bool:
        """End an attempt that has no process yet, and say whether it was one.

        Without a ``reason`` only a cancelled one is ended.
        """
        attempt = uow.attempts.get(attempt_id)
        lifecycle = JobLifecycle(uow, now=self._clock())
        if attempt.status.is_terminal or lifecycle.was_started(attempt):
            return False
        if uow.jobs.get(attempt.job_id).status is JobStatus.CANCELLING:
            lifecycle.conclude(
                attempt.job_id, target=JobStatus.CANCELLED, outcome=Outcome(), retry_delay=None
            )
        elif reason is not None:
            lifecycle.withdraw(attempt.job_id, error_message=reason)
            _log.warning("attempt.withdrawn", job_id=attempt.job_id, attempt_id=attempt_id)
        else:
            return False
        return True

    # Requests from workers

    def sync(self, name: str, report: SyncRequest) -> SyncResponse:
        """Take in a worker's state and say what it should do."""
        if report.protocol != PROTOCOL_VERSION:
            raise WorkerIncompatibleError(PROTOCOL_VERSION, report.protocol)
        link = self._link(name)
        with link.lock:
            if self._links.get(name) is not link:
                raise NotFoundError("Worker", name)  # Removed while this waited.
            self._admit(link, report)
            self._record_contact(link, report)
            if report.telemetry is not None and not report.leaving:
                self._take_telemetry(link, report.telemetry)
            reply = self._reconcile(link, report)
            if report.leaving:
                self._go_offline(link)
                self._take_back(link)
            else:
                link.seen_at = self._monotonic()
                if not link.connected:
                    link.connected = True
                    _log.info("worker.online", worker=name, version=report.capabilities.version)
        return reply.build()

    def append_log(
        self, name: str, attempt_id: str, stream: LogStream, *, offset: int, data: bytes
    ) -> int:
        """Store output of an attempt and return how much of it has arrived."""
        with self._database.read() as uow:
            attempt = uow.attempts.get(attempt_id)
            if attempt.worker != name:
                raise NotFoundError("Attempt", attempt_id)
            log = next(
                (item for item in uow.logs.list_for_attempt(attempt_id) if item.stream is stream),
                None,
            )
        if attempt.status.is_terminal or log is None:
            raise ConflictError(
                f"Attempt '{attempt_id}' takes no more output.", details={"attempt_id": attempt_id}
            )
        return self._logs.append(log.file_path, offset=offset, data=data)

    def _admit(self, link: _Link, report: SyncRequest) -> None:
        """Make sure that this is the latest word from the right machine."""
        if report.session in link.replaced:
            raise WorkerReplacedError(link.name)
        if report.session == link.session:
            if report.sequence <= link.sequence:
                raise ConflictError("A later request has already been answered.")
            link.sequence = report.sequence
            return
        with self._database.read() as uow:
            known = uow.workers.get(link.name).machine_id
            lifecycle = JobLifecycle(uow, now=self._clock())
            if known not in (None, report.machine_id) and any(
                lifecycle.was_started(attempt)
                for attempt in uow.attempts.list_in_progress(worker=link.name)
            ):
                # It would find no processes there and report them gone.
                raise WorkerElsewhereError(link.name)
        if link.session is not None:
            link.replaced.add(link.session)
        link.session, link.sequence = report.session, report.sequence
        link.contact = None

    def _record_contact(self, link: _Link, report: SyncRequest) -> None:
        now = self._monotonic()
        if (
            link.contact is not None
            and link.contact[1] == report.capabilities
            and now - link.contact[0] < _CONTACT_WRITE_SECONDS
        ):
            return
        with self._database.write() as uow:
            uow.workers.record_contact(
                link.name,
                machine_id=report.machine_id,
                capabilities=report.capabilities,
                now=self._clock(),
            )
        link.contact = (now, report.capabilities)

    def _take_telemetry(self, link: _Link, report: TelemetryReport) -> None:
        now = self._clock()
        elsewhere = self._devices_elsewhere(link)
        problems = list(report.problems)
        devices = []
        for gpu in report.gpus:
            if gpu.uuid in elsewhere:
                # Two parties would promise the same memory.
                problems.append(
                    f"GPU '{gpu.uuid}' is already used by {elsewhere[gpu.uuid]}, so it is ignored."
                )
                continue
            devices.append(
                DeviceSnapshot(
                    DiscoveredGPU(gpu.uuid, gpu.index, gpu.name, gpu.total_memory_mb),
                    None
                    if gpu.error is not None
                    else GPUMetrics(
                        used_memory_mb=gpu.used_memory_mb,
                        free_memory_mb=gpu.free_memory_mb,
                        gpu_utilization_percent=gpu.gpu_utilization_percent,
                        memory_utilization_percent=gpu.memory_utilization_percent,
                        temperature_celsius=gpu.temperature_celsius,
                        power_watts=gpu.power_watts,
                    ),
                    gpu.error,
                )
            )
        snapshot = HardwareSnapshot(
            sampled_at=now - timedelta(seconds=min(report.sampled_ago, 1e9)),
            devices=tuple(devices),
            driver_version=report.driver_version,
            backend_error=report.backend_error,
            problems=tuple(problems),
        )
        previous = link.telemetry[1].problems if link.telemetry else ()
        for problem in problems:
            if problem not in previous:
                _log.warning("worker.gpu_problem", worker=link.name, error=problem)
        link.registry.sync(tuple(item.device for item in devices), now=now)
        link.telemetry = (self._monotonic() - report.sampled_ago, snapshot)
        link.history.record(snapshot)

    def _devices_elsewhere(self, link: _Link) -> dict[str, str]:
        states = [("the daemon's own machine", self._local_telemetry())]
        states += [
            (f"worker '{item.name}'", item.state)
            for item in self.telemetry()
            if item.name != link.name
        ]
        return {
            device.device.uuid: owner
            for owner, state in states
            if state.freshness is Freshness.FRESH and state.snapshot is not None
            for device in state.snapshot.devices
        }

    # Comparing what the worker has with what it should have

    def _reconcile(self, link: _Link, report: SyncRequest) -> _Reply:
        reply = _Reply()
        with self._database.read() as uow:
            wanted = {item.id: item for item in uow.attempts.list_in_progress(worker=link.name)}
        reported = {item.attempt_id: item for item in report.attempts}
        for attempt in wanted.values():
            try:
                if (found := reported.get(attempt.id)) is not None:
                    self._follow(link, attempt, found, reply)
                else:
                    self._hand_over(link, attempt, report, reply)
            except Exception:
                # The others still count. This one is looked at again with the next request.
                _log.exception("worker.reconcile_failed", worker=link.name, attempt_id=attempt.id)
        for item in report.attempts:
            if item.attempt_id not in wanted:
                # Ended here already, perhaps because the worker was removed and added again.
                (reply.forget if item.ended else reply.stop).append(item.attempt_id)
        reply.forget += [item for item in (*report.accepted, *report.refused) if item not in wanted]
        return reply

    def _hand_over(
        self, link: _Link, attempt: JobAttempt, report: SyncRequest, reply: _Reply
    ) -> None:
        """Bring an attempt to the worker, which does not have it."""
        with self._database.write() as uow:
            now = self._clock()
            lifecycle = JobLifecycle(uow, now=now)
            attempt = uow.attempts.get(attempt.id)
            if attempt.status.is_terminal or self._settle_unstarted(uow, attempt.id, reason=None):
                reply.forget.append(attempt.id)
                return
            job = uow.jobs.get(attempt.job_id)
            started = lifecycle.was_started(attempt)
            if attempt.id in report.refused:
                self._conclude(
                    uow,
                    link,
                    attempt,
                    EndReport(
                        status="FAILED",
                        ago=0,
                        termination_reason="refused",
                        error_message=f"The worker '{link.name}' could not start the job: "
                        f"{report.refused[attempt.id]}",
                    ),
                )
                reply.forget.append(attempt.id)
            elif attempt.id in report.accepted:
                if job.status is JobStatus.CANCELLING:
                    # It was told to start, but that answer was lost, so there is no process.
                    lifecycle.conclude(
                        job.id, target=JobStatus.CANCELLED, outcome=Outcome(), retry_delay=None
                    )
                    reply.forget.append(attempt.id)
                    return
                if not started:
                    lifecycle.advance(
                        job.id, expected=JobStatus.SCHEDULED, target=JobStatus.STARTING
                    )
                    for stream in LogStream:
                        path = f"{job.id}/{attempt.attempt_number}/{stream.value}"
                        uow.logs.create(attempt.id, stream, file_path=path, now=now)
                reply.start.append(attempt.id)
            elif started:
                reply.adopt.append(self._assign(job, attempt))
            elif not report.leaving:
                reply.offers.append(self._assign(job, attempt))

    def _follow(
        self, link: _Link, attempt: JobAttempt, report: AttemptReport, reply: _Reply
    ) -> None:
        """Record what the worker says about an attempt that it was told to start."""
        with self._database.write() as uow:
            now = self._clock()
            attempt = uow.attempts.get(attempt.id)
            if attempt.status.is_terminal:
                (reply.forget if report.ended else reply.stop).append(attempt.id)
                return
            job = uow.jobs.get(attempt.job_id)
            if report.pid is not None and attempt.pid is None:
                started_at = now - timedelta(seconds=min(report.started_ago or 0, 1e9))
                uow.attempts.record_process(
                    attempt.id,
                    pid=report.pid,
                    pgid=report.pid,
                    process_start_identity=report.process_start_identity,
                    now=max(started_at, job.updated_at),
                )
                if job.status is JobStatus.STARTING:
                    job = JobLifecycle(uow, now=now).advance(
                        job.id,
                        expected=JobStatus.STARTING,
                        target=JobStatus.RUNNING,
                        payload={"pid": report.pid},
                    )
                    _log.info(
                        "job.started",
                        job_id=job.id,
                        attempt_id=attempt.id,
                        gpu_uuids=attempt.gpu_uuids,
                        worker=link.name,
                    )
            known = uow.reservations.list_held_for_attempt(attempt.id)
            for reservation in known:
                peak = report.peak_memory_mb.get(reservation.gpu_uuid, 0)
                if peak > (reservation.peak_memory_mb or 0):
                    uow.reservations.record_usage(
                        attempt.id, reservation.gpu_uuid, used_memory_mb=min(peak, _MAX_PEAK_MB)
                    )
            if report.ended is not None:
                self._conclude(uow, link, uow.attempts.get(attempt.id), report.ended)
                reply.forget.append(attempt.id)
            elif job.status is JobStatus.CANCELLING:
                reply.stop.append(attempt.id)

    def _conclude(self, uow: UnitOfWork, link: _Link, attempt: JobAttempt, end: EndReport) -> None:
        job = uow.jobs.get(attempt.job_id)
        # It may have ended long ago, while the connection was down.
        earliest = max(job.updated_at, attempt.started_at or job.updated_at)
        now = max(self._clock() - timedelta(seconds=min(end.ago, 1e9)), earliest)
        target = JobStatus(end.status)
        reason, message = end.termination_reason, end.error_message
        if reason is not None and reason in _MESSAGES:
            reason, message = _MESSAGES[reason]
            message = message.format(link.name)
        if target is JobStatus.CANCELLED and job.status is not JobStatus.CANCELLING:
            target, reason = JobStatus.INTERRUPTED, "worker_lost"
            message = f"The worker '{link.name}' stopped the job, which nobody had asked for."
        if target is JobStatus.INTERRUPTED:
            retry = self._execution.retry_interrupted
        else:
            retry = reason != "launch_failed"  # It would fail the same way again.
        for log in uow.logs.list_for_attempt(attempt.id):
            _, _, size = self._logs.read_bytes(log.file_path, offset=0, limit=0)
            uow.logs.set_size(log.id, size_bytes=size)
        JobLifecycle(uow, now=now).conclude(
            job.id,
            target=target,
            outcome=Outcome(
                exit_code=end.exit_code, termination_reason=reason, error_message=message
            ),
            retry_delay=self._execution.retry_delay if retry else None,
        )
        final = uow.attempts.get(attempt.id)
        self._metrics.attempt_finished(
            final.status,
            seconds=None
            if attempt.started_at is None
            else (now - attempt.started_at).total_seconds(),
        )
        _log.info(
            "attempt.finished",
            job_id=job.id,
            attempt_id=attempt.id,
            gpu_uuids=attempt.gpu_uuids,
            worker=link.name,
            status=final.status.value,
            exit_code=end.exit_code,
            termination_reason=final.termination_reason,
        )

    def _assign(self, job: Job, attempt: JobAttempt) -> Assignment:
        started_ago = None
        if attempt.started_at is not None:
            started_ago = max((self._clock() - attempt.started_at).total_seconds(), 0)
        return Assignment(
            job_id=job.id,
            attempt_id=attempt.id,
            gpu_uuids=attempt.gpu_uuids,
            spec=job.spec.model_dump(mode="json"),
            progress_token=self._progress_tokens.issue(attempt.id),
            pid=attempt.pid,
            process_start_identity=attempt.process_start_identity,
            started_ago=started_ago,
        )
