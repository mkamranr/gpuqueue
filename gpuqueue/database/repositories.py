"""Repositories: the only code that reads or writes database rows.

They accept and return immutable domain records, and take the current time from the caller so that
behaviour is deterministic under test. Each method runs inside the caller's transaction; nothing is
durable until the surrounding :class:`UnitOfWork` commits.

Status changes name the state the caller believes the record is in. Together with SQLite's
up-front write lock (or ``FOR UPDATE`` elsewhere), that makes them compare-and-set operations.
"""

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import ColumnElement, Integer, delete, func, literal_column, or_, select
from sqlalchemy.orm import Session

from gpuqueue.constants import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    MAX_PROGRESS_MESSAGE_LENGTH,
)
from gpuqueue.database.base import Base
from gpuqueue.database.models import (
    ApiKeyRow,
    AuditRow,
    GPUDeviceRow,
    JobAttemptRow,
    JobEventRow,
    JobLogRow,
    JobRow,
    ResourceReservationRow,
    SystemSettingRow,
    WorkerRow,
)
from gpuqueue.domain import (
    ApiKey,
    AttemptStatus,
    AuditRecord,
    EventType,
    ExecutionPolicy,
    GPUDevice,
    Job,
    JobAttempt,
    JobEvent,
    JobLog,
    JobPriority,
    JobSpec,
    JobStatus,
    LogStream,
    Reservation,
    ReservationStatus,
    ResourceRequest,
    Role,
    Worker,
    WorkerCapabilities,
)
from gpuqueue.domain.enums import (
    ensure_attempt_transition,
    ensure_job_transition,
    ensure_reservation_transition,
)
from gpuqueue.domain.jobs import validate_log_path
from gpuqueue.exceptions import (
    ConflictError,
    NotFoundError,
    ReservationConflictError,
    StaleStateError,
)


@dataclass(frozen=True, slots=True)
class Page[T]:
    """One page of results plus the number of records matching the filters overall."""

    items: list[T]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class RunRecord:
    """When an attempt ran, for statistics."""

    attempt_number: int
    gpu_uuids: tuple[str, ...]
    submitted_at: datetime
    started_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class StoredEvent:
    """An event together with what it is about, as that is now."""

    position: int
    """Among the events of all jobs."""
    event: JobEvent
    job: Job
    attempt: JobAttempt | None


class UnitOfWork:
    """Repositories sharing one session, and therefore one transaction."""

    def __init__(self, session: Session) -> None:
        self.jobs = JobRepository(session)
        self.attempts = AttemptRepository(session)
        self.gpus = GPURepository(session)
        self.reservations = ReservationRepository(session)
        self.events = EventRepository(session)
        self.logs = LogRepository(session)
        self.settings = SettingsRepository(session)
        self.workers = WorkerRepository(session)
        self.keys = KeyRepository(session)
        self.audit = AuditRepository(session)


class _Repository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def _require[R: Base](self, model: type[R], entity: str, identifier: str) -> R:
        row = self._session.get(model, identifier)
        if row is None:
            raise NotFoundError(entity, identifier)
        return row

    def _require_for_update[R: Base](self, model: type[R], entity: str, identifier: str) -> R:
        row = self._session.get(model, identifier, with_for_update=True)
        if row is None:
            raise NotFoundError(entity, identifier)
        return row


class JobRepository(_Repository):
    def create(
        self,
        spec: JobSpec,
        *,
        now: datetime,
        idempotency_key: str | None = None,
        request_fingerprint: str | None = None,
        job_id: str | None = None,
        submitted_by: str | None = None,
    ) -> Job:
        """Persist a new job in ``QUEUED``. A worker passes the ID that the job already has."""
        row = JobRow(
            id=job_id or _new_id(),
            name=spec.name,
            group_name=spec.group,
            status=JobStatus.QUEUED,
            priority=int(spec.priority),
            command_json=list(spec.command),
            working_dir=spec.working_dir,
            environment_json=spec.environment,
            resource_spec_json=spec.resources.model_dump(mode="json"),
            execution_spec_json=spec.execution.model_dump(mode="json"),
            metadata_json=spec.metadata,
            idempotency_key=idempotency_key,
            request_fingerprint=request_fingerprint,
            submitted_by=submitted_by,
            created_at=now,
            updated_at=now,
        )
        self._session.add(row)
        self._session.flush()
        return _to_job(row)

    def delete(self, job_id: str) -> None:
        """Delete a job and all that refers to it. Only workers do; the daemon keeps history."""
        row = self._require_for_update(JobRow, "Job", job_id)
        for model in (JobEventRow, JobLogRow, ResourceReservationRow, JobAttemptRow):
            self._session.execute(delete(model).where(model.job_id == job_id))
        self._session.delete(row)
        self._session.flush()

    def get(self, job_id: str) -> Job:
        return _to_job(self._require(JobRow, "Job", job_id))

    def find_by_idempotency_key(self, key: str) -> tuple[Job, str | None] | None:
        """Return the job submitted with ``key`` and the fingerprint of its request."""
        row = self._session.scalar(select(JobRow).where(JobRow.idempotency_key == key))
        return None if row is None else (_to_job(row), row.request_fingerprint)

    def list(
        self,
        *,
        statuses: Collection[JobStatus] | None = None,
        priority: JobPriority | None = None,
        group: str | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> Page[Job]:
        """Return matching jobs, newest first. Both time bounds are exclusive."""
        _check_page(limit, offset)
        query = select(JobRow)
        if statuses is not None:
            query = query.where(JobRow.status.in_(statuses))
        if priority is not None:
            query = query.where(JobRow.priority == int(priority))
        if group is not None:
            query = query.where(JobRow.group_name == group)
        if created_after is not None:
            query = query.where(JobRow.created_at > created_after)
        if created_before is not None:
            query = query.where(JobRow.created_at < created_before)
        total = self._session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = self._session.scalars(
            query.order_by(JobRow.created_at.desc(), JobRow.id.desc()).limit(limit).offset(offset)
        )
        return Page([_to_job(row) for row in rows], total, limit, offset)

    def list_by_status(self, statuses: Collection[JobStatus]) -> Sequence[Job]:
        """Return every job in ``statuses``: highest base priority first, then oldest first."""
        rows = self._session.scalars(
            select(JobRow)
            .where(JobRow.status.in_(statuses))
            .order_by(JobRow.priority.desc(), JobRow.created_at, JobRow.id)
        )
        return [_to_job(row) for row in rows]

    def list_due_retries(self, now: datetime) -> Sequence[Job]:
        rows = self._session.scalars(
            select(JobRow)
            .where(JobRow.status == JobStatus.RETRY_WAIT, JobRow.retry_at <= now)
            .order_by(JobRow.retry_at, JobRow.id)
        )
        return [_to_job(row) for row in rows]

    def list_ended_since(self, moment: datetime) -> Sequence[tuple[JobStatus, datetime]]:
        """Return the status and end of every job that ended at ``moment`` or later."""
        rows = self._session.execute(
            select(JobRow.status, JobRow.finished_at).where(
                JobRow.status.in_([status for status in JobStatus if status.is_terminal]),
                JobRow.finished_at >= moment,
            )
        )
        return [(status, finished_at) for status, finished_at in rows if finished_at is not None]

    def oldest_submission(self, statuses: Collection[JobStatus]) -> datetime | None:
        return self._session.scalar(
            select(func.min(JobRow.created_at)).where(JobRow.status.in_(statuses))
        )

    def count_by_status(self) -> dict[JobStatus, int]:
        rows = self._session.execute(select(JobRow.status, func.count()).group_by(JobRow.status))
        counts = dict.fromkeys(JobStatus, 0)
        for status, count in rows:
            counts[status] = count
        return counts

    def transition(
        self,
        job_id: str,
        *,
        expected: JobStatus,
        target: JobStatus,
        now: datetime,
        error_message: str | None = None,
        retry_at: datetime | None = None,
    ) -> Job:
        """Move a job between states, keeping its timestamps and error consistent.

        Only ``core.lifecycle`` may call this; it also updates the attempt and the event log.

        ``error_message`` describes the outcome, so it is replaced whenever a terminal state is
        reached and otherwise left alone. ``retry_at`` is when a job in ``RETRY_WAIT`` is due.
        """
        ensure_job_transition(expected, target)
        if error_message is not None and not target.is_terminal:
            raise ValueError("error_message is only meaningful for terminal states")
        row = self._require_for_update(JobRow, "Job", job_id)
        if row.status is not expected:
            raise StaleStateError("Job", job_id, expected, row.status)
        if (retry_at is not None) != (target is JobStatus.RETRY_WAIT):
            raise ValueError("retry_at belongs to RETRY_WAIT, and only to it")
        row.status = target
        row.updated_at = now
        row.retry_at = retry_at
        if target is JobStatus.RUNNING and expected is not JobStatus.PAUSING:
            row.started_at = now
        if target.is_terminal:
            row.finished_at = now
            row.error_message = error_message
        elif expected.is_terminal:
            row.finished_at = None
        self._session.flush()
        return _to_job(row)

    def set_progress(
        self, job_id: str, *, percent: float | None, message: str | None, now: datetime
    ) -> Job:
        if percent is not None and not 0 <= percent <= 100:
            raise ValueError("progress must be between 0 and 100")
        if message is not None and len(message) > MAX_PROGRESS_MESSAGE_LENGTH:
            raise ValueError(
                f"progress messages must not exceed {MAX_PROGRESS_MESSAGE_LENGTH} characters"
            )
        row = self._require_for_update(JobRow, "Job", job_id)
        row.progress_percent = percent
        row.progress_message = message
        row.progress_updated_at = now
        row.updated_at = now
        self._session.flush()
        return _to_job(row)

    def clear_progress(self, job_id: str, *, now: datetime) -> Job:
        row = self._require_for_update(JobRow, "Job", job_id)
        row.progress_percent = row.progress_message = row.progress_updated_at = None
        row.updated_at = now
        self._session.flush()
        return _to_job(row)


class AttemptRepository(_Repository):
    def create(
        self, job_id: str, *, gpu_uuids: Sequence[str], attempt_id: str | None = None
    ) -> JobAttempt:
        """Create the job's next attempt in ``SCHEDULED``, on the machine that has the GPUs.

        A worker passes the ID that the attempt already has.
        """
        self._require_for_update(JobRow, "Job", job_id)
        latest = self.latest_for_job(job_id)
        if latest is not None and not latest.status.is_terminal:
            raise ConflictError(
                f"Job '{job_id}' already has an attempt in progress.",
                details={"job_id": job_id, "attempt_id": latest.id},
            )
        # Reserving a GPU checks that it exists.
        devices = [self._session.get(GPUDeviceRow, uuid) for uuid in gpu_uuids]
        machines = {device.worker for device in devices if device is not None}
        if len(machines) > 1:
            raise ReservationConflictError(
                "The GPUs of an attempt must be in the same machine.",
                details={"job_id": job_id, "gpu_uuids": list(gpu_uuids)},
            )
        row = JobAttemptRow(
            id=attempt_id or _new_id(),
            job_id=job_id,
            attempt_number=1 if latest is None else latest.attempt_number + 1,
            status=AttemptStatus.SCHEDULED,
            gpu_uuids_json=[*gpu_uuids],
            worker=next(iter(machines), None),
        )
        self._session.add(row)
        self._session.flush()
        return _to_attempt(row)

    def get(self, attempt_id: str) -> JobAttempt:
        return _to_attempt(self._require(JobAttemptRow, "Attempt", attempt_id))

    def list_for_job(self, job_id: str) -> Sequence[JobAttempt]:
        rows = self._session.scalars(
            select(JobAttemptRow)
            .where(JobAttemptRow.job_id == job_id)
            .order_by(JobAttemptRow.attempt_number)
        )
        return [_to_attempt(row) for row in rows]

    def latest_for_job(self, job_id: str) -> JobAttempt | None:
        row = self._session.scalar(
            select(JobAttemptRow)
            .where(JobAttemptRow.job_id == job_id)
            .order_by(JobAttemptRow.attempt_number.desc())
            .limit(1)
        )
        return None if row is None else _to_attempt(row)

    def list_in_progress(self, *, worker: str | None = None) -> Sequence[JobAttempt]:
        """Return every attempt that has not reached a terminal state, or those on one worker."""
        query = select(JobAttemptRow).where(
            JobAttemptRow.status.in_([s for s in AttemptStatus if not s.is_terminal])
        )
        if worker is not None:
            query = query.where(JobAttemptRow.worker == worker)
        rows = self._session.scalars(query.order_by(JobAttemptRow.job_id))
        return [_to_attempt(row) for row in rows]

    def list_run_since(self, moment: datetime) -> Sequence[RunRecord]:
        """Return every attempt whose process ran at ``moment`` or later, even if it still does."""
        rows = self._session.execute(
            select(
                JobAttemptRow.attempt_number,
                JobAttemptRow.gpu_uuids_json,
                JobRow.created_at,
                JobAttemptRow.started_at,
                JobAttemptRow.finished_at,
            )
            .join(JobRow, JobRow.id == JobAttemptRow.job_id)
            .where(
                JobAttemptRow.started_at.is_not(None),
                or_(JobAttemptRow.finished_at.is_(None), JobAttemptRow.finished_at >= moment),
            )
        )
        return [
            RunRecord(number, tuple(gpus), submitted, started, finished)
            for number, gpus, submitted, started, finished in rows
            if started is not None
        ]

    def record_process(
        self,
        attempt_id: str,
        *,
        pid: int,
        pgid: int,
        process_start_identity: str | None,
        now: datetime,
    ) -> JobAttempt:
        """Record the process launched for an attempt. This can only happen once.

        Cancellation may be requested during the launch, so ``CANCELLING`` is accepted too.
        """
        row = self._require_for_update(JobAttemptRow, "Attempt", attempt_id)
        if row.status not in (AttemptStatus.STARTING, AttemptStatus.CANCELLING):
            raise StaleStateError("Attempt", attempt_id, AttemptStatus.STARTING, row.status)
        if row.pid is not None:
            raise ConflictError(
                f"Attempt '{attempt_id}' already has a process.",
                details={"attempt_id": attempt_id},
            )
        row.pid = pid
        row.pgid = pgid
        row.process_start_identity = process_start_identity
        row.started_at = now
        self._session.flush()
        return _to_attempt(row)

    def transition(
        self,
        attempt_id: str,
        *,
        expected: AttemptStatus,
        target: AttemptStatus,
        now: datetime,
        exit_code: int | None = None,
        termination_reason: str | None = None,
        error_message: str | None = None,
    ) -> JobAttempt:
        """Move an attempt between states. Outcome fields are only accepted by terminal states.

        Only ``core.lifecycle`` may call this, so that the job always changes with it.
        """
        ensure_attempt_transition(expected, target)
        outcome = (exit_code, termination_reason, error_message)
        if not target.is_terminal and any(value is not None for value in outcome):
            raise ValueError("an outcome can only be recorded with a terminal state")
        row = self._require_for_update(JobAttemptRow, "Attempt", attempt_id)
        if row.status is not expected:
            raise StaleStateError("Attempt", attempt_id, expected, row.status)
        row.status = target
        if target.is_terminal:
            row.finished_at = now
            row.exit_code, row.termination_reason, row.error_message = outcome
        self._session.flush()
        return _to_attempt(row)


class GPURepository(_Repository):
    def upsert(
        self,
        *,
        uuid: str,
        current_index: int,
        name: str,
        total_memory_mb: int,
        now: datetime,
        worker: str | None = None,
    ) -> GPUDevice:
        """Record an observed device. An operator's ``enabled`` choice is preserved.

        A device can move to another machine, so ``worker`` is where it is now.
        """
        row = self._session.get(GPUDeviceRow, uuid, with_for_update=True)
        if row is None:
            row = GPUDeviceRow(uuid=uuid, enabled=True)
            self._session.add(row)
        row.current_index = current_index
        row.name = name
        row.total_memory_mb = total_memory_mb
        row.last_seen_at = now
        row.worker = worker
        self._session.flush()
        return _to_gpu(row)

    def get(self, gpu_uuid: str) -> GPUDevice:
        return _to_gpu(self._require(GPUDeviceRow, "GPU", gpu_uuid))

    def list(self) -> Sequence[GPUDevice]:
        rows = self._session.scalars(
            select(GPUDeviceRow).order_by(GPUDeviceRow.current_index, GPUDeviceRow.uuid)
        )
        return [_to_gpu(row) for row in rows]

    def set_enabled(self, gpu_uuid: str, *, enabled: bool) -> GPUDevice:
        row = self._require_for_update(GPUDeviceRow, "GPU", gpu_uuid)
        row.enabled = enabled
        self._session.flush()
        return _to_gpu(row)


class ReservationRepository(_Repository):
    def create_pending(
        self,
        *,
        attempt_id: str,
        gpu_uuid: str,
        reserved_memory_mb: int | None,
        exclusive: bool,
        now: datetime,
    ) -> Reservation:
        """Claim one of an attempt's GPUs, enforcing exclusivity.

        Memory admission is the scheduler's responsibility. ``reserved_memory_mb=None`` records an
        unknown requirement.
        """
        # Locking the GPU serialises competing claims on it.
        self._require_for_update(GPUDeviceRow, "GPU", gpu_uuid)
        attempt = self._require(JobAttemptRow, "Attempt", attempt_id)
        if attempt.status.is_terminal:
            raise ReservationConflictError(
                f"Attempt '{attempt_id}' has already finished.",
                details={"attempt_id": attempt_id},
            )
        if gpu_uuid not in attempt.gpu_uuids_json:
            raise ReservationConflictError(
                f"Attempt '{attempt_id}' is not assigned to GPU '{gpu_uuid}'.",
                details={"attempt_id": attempt_id, "gpu_uuid": gpu_uuid},
            )
        if any(item.gpu_uuid == gpu_uuid for item in self.list_held_for_attempt(attempt_id)):
            raise ReservationConflictError(
                f"Attempt '{attempt_id}' already holds a reservation for GPU '{gpu_uuid}'.",
                details={"attempt_id": attempt_id, "gpu_uuid": gpu_uuid},
            )
        held = self.list_held(gpu_uuid=gpu_uuid)
        if held and (exclusive or any(other.exclusive for other in held)):
            raise ReservationConflictError(
                f"GPU '{gpu_uuid}' cannot be reserved because of an exclusive claim.",
                details={"gpu_uuid": gpu_uuid, "held_reservations": [r.id for r in held]},
            )
        row = ResourceReservationRow(
            id=_new_id(),
            job_id=attempt.job_id,
            attempt_id=attempt_id,
            group_name=self._require(JobRow, "Job", attempt.job_id).group_name,
            gpu_uuid=gpu_uuid,
            reserved_memory_mb=reserved_memory_mb,
            exclusive=exclusive,
            status=ReservationStatus.PENDING,
            created_at=now,
        )
        self._session.add(row)
        self._session.flush()
        return _to_reservation(row)

    def get(self, reservation_id: str) -> Reservation:
        return _to_reservation(self._require(ResourceReservationRow, "Reservation", reservation_id))

    def list_held_for_attempt(self, attempt_id: str) -> Sequence[Reservation]:
        rows = self._session.scalars(
            select(ResourceReservationRow)
            .where(
                ResourceReservationRow.attempt_id == attempt_id,
                ResourceReservationRow.status != ReservationStatus.RELEASED,
            )
            .order_by(ResourceReservationRow.gpu_uuid)
        )
        return [_to_reservation(row) for row in rows]

    def peak_memory_mb(self, attempt_id: str) -> int | None:
        """Return the most memory measured for an attempt on any one GPU."""
        return self._session.scalar(
            select(func.max(ResourceReservationRow.peak_memory_mb)).where(
                ResourceReservationRow.attempt_id == attempt_id
            )
        )

    def record_usage(self, attempt_id: str, gpu_uuid: str, *, used_memory_mb: int) -> None:
        """Raise the measured peak of a held reservation, if there is one."""
        row = self._session.scalar(
            select(ResourceReservationRow).where(
                ResourceReservationRow.attempt_id == attempt_id,
                ResourceReservationRow.gpu_uuid == gpu_uuid,
                ResourceReservationRow.status != ReservationStatus.RELEASED,
            )
        )
        if row is not None:
            row.peak_memory_mb = max(row.peak_memory_mb or 0, used_memory_mb)
            self._session.flush()

    def list_peaks(self, *, name: str, group: str | None, limit: int) -> Sequence[int]:
        """Return the peak per GPU of the latest completed attempts of jobs with this name."""
        peak = func.max(ResourceReservationRow.peak_memory_mb)
        rows = self._session.scalars(
            select(peak)
            .join(JobAttemptRow, JobAttemptRow.id == ResourceReservationRow.attempt_id)
            .join(JobRow, JobRow.id == JobAttemptRow.job_id)
            .where(
                JobRow.name == name,
                JobRow.group_name.is_not_distinct_from(group),
                JobAttemptRow.status == AttemptStatus.COMPLETED,
            )
            .group_by(JobAttemptRow.id)
            .having(peak.is_not(None))
            .order_by(JobAttemptRow.finished_at.desc())
            .limit(limit)
        )
        return [value for value in rows if value is not None]

    def list_held(self, *, gpu_uuid: str | None = None) -> Sequence[Reservation]:
        """Return reservations that still block capacity, including those being released."""
        query = select(ResourceReservationRow).where(
            ResourceReservationRow.status != ReservationStatus.RELEASED
        )
        if gpu_uuid is not None:
            query = query.where(ResourceReservationRow.gpu_uuid == gpu_uuid)
        rows = self._session.scalars(
            query.order_by(ResourceReservationRow.created_at, ResourceReservationRow.id)
        )
        return [_to_reservation(row) for row in rows]

    def list_for_attempt(self, attempt_id: str) -> Sequence[Reservation]:
        """Return an attempt's reservations, including released ones."""
        rows = self._session.scalars(
            select(ResourceReservationRow).where(ResourceReservationRow.attempt_id == attempt_id)
        )
        return [_to_reservation(row) for row in rows]

    def transition(
        self,
        reservation_id: str,
        *,
        expected: ReservationStatus,
        target: ReservationStatus,
        now: datetime,
    ) -> Reservation:
        """Move a reservation between states. Only ``core.lifecycle`` may call this.

        Only pass ``RELEASED`` once the attempt's whole process group is confirmed gone. The
        database cannot verify that; it is the caller's obligation.
        """
        ensure_reservation_transition(expected, target)
        row = self._require_for_update(ResourceReservationRow, "Reservation", reservation_id)
        if row.status is not expected:
            raise StaleStateError("Reservation", reservation_id, expected, row.status)
        row.status = target
        if target is ReservationStatus.ACTIVE:
            row.activated_at = now
        if target is ReservationStatus.RELEASED:
            row.released_at = now
        self._session.flush()
        return _to_reservation(row)


_POSITION: Final[ColumnElement[int]] = literal_column("job_events.rowid", Integer)
"""SQLite counts rows as they are stored, across all jobs. Events are never deleted here."""


class EventRepository(_Repository):
    """Append-only by construction: there is no update or delete."""

    def append(
        self,
        job_id: str,
        event_type: EventType,
        *,
        now: datetime,
        attempt_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> JobEvent:
        """Append an event. Payloads must not contain secrets."""
        self._require_for_update(JobRow, "Job", job_id)
        if attempt_id is not None:
            _check_attempt_belongs(self._require(JobAttemptRow, "Attempt", attempt_id), job_id)
        latest = self._session.scalar(
            select(func.max(JobEventRow.sequence)).where(JobEventRow.job_id == job_id)
        )
        row = JobEventRow(
            id=_new_id(),
            job_id=job_id,
            attempt_id=attempt_id,
            sequence=(latest or 0) + 1,
            event_type=event_type.value,
            payload_json=payload or {},
            created_at=now,
        )
        self._session.add(row)
        self._session.flush()
        return _to_event(row)

    def latest(self, job_id: str, event_type: EventType) -> JobEvent | None:
        row = self._session.scalar(
            select(JobEventRow)
            .where(JobEventRow.job_id == job_id, JobEventRow.event_type == event_type)
            .order_by(JobEventRow.sequence.desc())
            .limit(1)
        )
        return None if row is None else _to_event(row)

    def last_position(self) -> int:
        """Return the position of the newest event of all jobs, or 0."""
        return self._session.scalar(select(func.max(_POSITION)).select_from(JobEventRow)) or 0

    def position_of(self, event_id: str | None) -> int | None:
        return self._session.scalar(select(_POSITION).where(JobEventRow.id == event_id))

    def id_at(self, position: int) -> str | None:
        return self._session.scalar(select(JobEventRow.id).where(_POSITION.in_([position])))

    def list_after(
        self, position: int, *, types: Collection[EventType], limit: int
    ) -> Sequence[StoredEvent]:
        """Return events of all jobs in the order in which they were stored, with positions."""
        rows = self._session.execute(
            select(_POSITION, JobEventRow, JobRow, JobAttemptRow)
            .join(JobRow, JobRow.id == JobEventRow.job_id)
            .outerjoin(JobAttemptRow, JobAttemptRow.id == JobEventRow.attempt_id)
            .where(position < _POSITION, JobEventRow.event_type.in_(types))
            .order_by(_POSITION)
            .limit(limit)
        )
        return [
            StoredEvent(position, _to_event(event), _to_job(job), attempt and _to_attempt(attempt))
            for position, event, job, attempt in rows
        ]

    def list_for_job(
        self, job_id: str, *, limit: int = DEFAULT_PAGE_SIZE, offset: int = 0
    ) -> Page[JobEvent]:
        """Return a job's events, oldest first."""
        _check_page(limit, offset)
        query = select(JobEventRow).where(JobEventRow.job_id == job_id)
        total = self._session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = self._session.scalars(
            query.order_by(JobEventRow.sequence).limit(limit).offset(offset)
        )
        return Page([_to_event(row) for row in rows], total, limit, offset)


class LogRepository(_Repository):
    def create(
        self, attempt_id: str, stream: LogStream, *, file_path: str, now: datetime
    ) -> JobLog:
        """Register a log file by its path relative to the log directory."""
        attempt = self._require(JobAttemptRow, "Attempt", attempt_id)
        row = JobLogRow(
            id=_new_id(),
            job_id=attempt.job_id,
            attempt_id=attempt_id,
            stream=stream,
            file_path=validate_log_path(file_path),
            size_bytes=0,
            created_at=now,
        )
        self._session.add(row)
        self._session.flush()
        return _to_log(row)

    def set_size(self, log_id: str, *, size_bytes: int) -> JobLog:
        row = self._require_for_update(JobLogRow, "Log", log_id)
        row.size_bytes = size_bytes
        self._session.flush()
        return _to_log(row)

    def list_for_attempt(self, attempt_id: str) -> Sequence[JobLog]:
        rows = self._session.scalars(
            select(JobLogRow).where(JobLogRow.attempt_id == attempt_id).order_by(JobLogRow.stream)
        )
        return [_to_log(row) for row in rows]

    def list_finished_before(self, moment: datetime) -> Sequence[JobLog]:
        """Return the logs of attempts that ended before ``moment``."""
        rows = self._session.scalars(
            select(JobLogRow)
            .join(JobAttemptRow, JobAttemptRow.id == JobLogRow.attempt_id)
            .where(JobAttemptRow.finished_at < moment)
            .order_by(JobAttemptRow.finished_at, JobLogRow.id)
        )
        return [_to_log(row) for row in rows]

    def delete(self, log_id: str) -> None:
        self._session.delete(self._require_for_update(JobLogRow, "Log", log_id))
        self._session.flush()


class WorkerRepository(_Repository):
    """Workers. One without a token has been removed, and is not returned."""

    def register(self, name: str, *, token_hash: str, now: datetime) -> Worker:
        """Add a worker. The name of a removed one can be used again."""
        row = self._session.get(WorkerRow, name, with_for_update=True)
        if row is not None and row.token_hash is not None:
            raise ConflictError(f"There already is a worker '{name}'.", details={"name": name})
        if row is None:
            row = WorkerRow(name=name)
            self._session.add(row)
        row.token_hash = token_hash
        row.enabled = True
        row.created_at = now
        row.last_seen_at = row.machine_id = row.capabilities_json = None
        self._session.flush()
        return _to_worker(row)

    def get(self, name: str) -> Worker:
        return _to_worker(self._active(name))

    def find_by_token_hash(self, token_hash: str) -> Worker | None:
        row = self._session.scalar(select(WorkerRow).where(WorkerRow.token_hash == token_hash))
        return None if row is None else _to_worker(row)

    def list(self) -> Sequence[Worker]:
        rows = self._session.scalars(
            select(WorkerRow).where(WorkerRow.token_hash.is_not(None)).order_by(WorkerRow.name)
        )
        return [_to_worker(row) for row in rows]

    def set_token(self, name: str, *, token_hash: str) -> Worker:
        row = self._active(name)
        row.token_hash = token_hash
        self._session.flush()
        return _to_worker(row)

    def set_enabled(self, name: str, *, enabled: bool) -> Worker:
        row = self._active(name)
        row.enabled = enabled
        self._session.flush()
        return _to_worker(row)

    def record_contact(
        self, name: str, *, machine_id: str, capabilities: WorkerCapabilities, now: datetime
    ) -> Worker:
        row = self._active(name)
        row.machine_id = machine_id
        row.capabilities_json = capabilities.model_dump(mode="json")
        row.last_seen_at = now
        self._session.flush()
        return _to_worker(row)

    def remove(self, name: str) -> None:
        """Take away a worker's access. Its row stays, because history refers to it."""
        self._active(name).token_hash = None
        self._session.flush()

    def _active(self, name: str) -> WorkerRow:
        row = self._session.get(WorkerRow, name, with_for_update=True)
        if row is None or row.token_hash is None:
            raise NotFoundError("Worker", name)
        return row


class KeyRepository(_Repository):
    """API keys. A removed one is deleted, so its name can be used again."""

    def add(
        self, name: str, *, key_hash: str, role: Role, now: datetime, expires_at: datetime | None
    ) -> ApiKey:
        if self._session.get(ApiKeyRow, name, with_for_update=True) is not None:
            raise ConflictError(f"There already is a key '{name}'.", details={"name": name})
        row = ApiKeyRow(
            name=name, key_hash=key_hash, role=role, created_at=now, expires_at=expires_at
        )
        self._session.add(row)
        self._session.flush()
        return _to_key(row)

    def replace(self, name: str, *, key_hash: str, expires_at: datetime | None) -> ApiKey:
        row = self._require_for_update(ApiKeyRow, "Key", name)
        row.key_hash = key_hash
        row.expires_at = expires_at
        self._session.flush()
        return _to_key(row)

    def find_by_hash(self, key_hash: str) -> ApiKey | None:
        row = self._session.scalar(select(ApiKeyRow).where(ApiKeyRow.key_hash == key_hash))
        return None if row is None else _to_key(row)

    def list(self) -> Sequence[ApiKey]:
        return [
            _to_key(row)
            for row in self._session.scalars(select(ApiKeyRow).order_by(ApiKeyRow.name))
        ]

    def record_use(self, name: str, *, now: datetime) -> None:
        row = self._session.get(ApiKeyRow, name, with_for_update=True)
        if row is not None:  # Else it has just been removed.
            row.last_used_at = now
            self._session.flush()

    def remove(self, name: str) -> None:
        self._session.delete(self._require_for_update(ApiKeyRow, "Key", name))
        self._session.flush()


class AuditRepository(_Repository):
    """Append-only by construction: there is no update or delete."""

    def append(
        self,
        *,
        actor: str,
        role: Role,
        action: str,
        target: str | None,
        request_id: str | None,
        now: datetime,
    ) -> None:
        self._session.add(
            AuditRow(
                at=now, actor=actor, role=role, action=action, target=target, request_id=request_id
            )
        )
        self._session.flush()

    def list(
        self,
        *,
        actor: str | None = None,
        action: str | None = None,
        target: str | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> Page[AuditRecord]:
        """Return changes, newest first."""
        _check_page(limit, offset)
        query = select(AuditRow)
        for column, wanted in (
            (AuditRow.actor, actor),
            (AuditRow.action, action),
            (AuditRow.target, target),
        ):
            if wanted is not None:
                query = query.where(column == wanted)
        total = self._session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = self._session.scalars(query.order_by(AuditRow.id.desc()).limit(limit).offset(offset))
        records = [
            AuditRecord(row.id, row.at, row.actor, row.role, row.action, row.target, row.request_id)
            for row in rows
        ]
        return Page(records, total, limit, offset)


class SettingsRepository(_Repository):
    """Runtime settings owned by the daemon. User configuration lives in the config file."""

    def get(self, key: str) -> Any:
        """Return the stored value. Raises :class:`NotFoundError` if the key was never set."""
        return self._require(SystemSettingRow, "Setting", key).value_json

    def set(self, key: str, value: Any, *, now: datetime) -> None:
        row = self._session.get(SystemSettingRow, key, with_for_update=True)
        if row is None:
            row = SystemSettingRow(key=key)
            self._session.add(row)
        row.value_json = value
        row.updated_at = now
        self._session.flush()

    def all(self) -> dict[str, Any]:
        rows = self._session.scalars(select(SystemSettingRow).order_by(SystemSettingRow.key))
        return {row.key: row.value_json for row in rows}


def _new_id() -> str:
    return str(uuid.uuid4())


def _check_page(limit: int, offset: int) -> None:
    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
    if offset < 0:
        raise ValueError("offset must not be negative")


def _check_attempt_belongs(attempt: JobAttemptRow, job_id: str) -> None:
    if attempt.job_id != job_id:
        raise ConflictError(
            f"Attempt '{attempt.id}' does not belong to job '{job_id}'.",
            details={"attempt_id": attempt.id, "job_id": job_id},
        )


def _to_job(row: JobRow) -> Job:
    return Job(
        id=row.id,
        spec=JobSpec(
            name=row.name,
            group=row.group_name,
            command=tuple(row.command_json),
            working_dir=row.working_dir,
            resources=ResourceRequest.model_validate(row.resource_spec_json),
            priority=JobPriority(row.priority),
            execution=ExecutionPolicy.model_validate(row.execution_spec_json),
            environment=row.environment_json,
            metadata=row.metadata_json,
        ),
        status=row.status,
        progress_percent=row.progress_percent,
        progress_message=row.progress_message,
        progress_updated_at=row.progress_updated_at,
        result=row.result_json,
        error_message=row.error_message,
        created_at=row.created_at,
        updated_at=row.updated_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        retry_at=row.retry_at,
        submitted_by=row.submitted_by,
    )


def _to_attempt(row: JobAttemptRow) -> JobAttempt:
    return JobAttempt(
        id=row.id,
        job_id=row.job_id,
        attempt_number=row.attempt_number,
        status=row.status,
        gpu_uuids=tuple(row.gpu_uuids_json),
        pid=row.pid,
        pgid=row.pgid,
        process_start_identity=row.process_start_identity,
        exit_code=row.exit_code,
        termination_reason=row.termination_reason,
        error_message=row.error_message,
        started_at=row.started_at,
        finished_at=row.finished_at,
        worker=row.worker,
    )


def _to_gpu(row: GPUDeviceRow) -> GPUDevice:
    return GPUDevice(
        uuid=row.uuid,
        current_index=row.current_index,
        name=row.name,
        total_memory_mb=row.total_memory_mb,
        enabled=row.enabled,
        last_seen_at=row.last_seen_at,
        worker=row.worker,
    )


def _to_worker(row: WorkerRow) -> Worker:
    return Worker(
        name=row.name,
        enabled=row.enabled,
        created_at=row.created_at,
        last_seen_at=row.last_seen_at,
        machine_id=row.machine_id,
        capabilities=None
        if row.capabilities_json is None
        else WorkerCapabilities.model_validate(row.capabilities_json),
    )


def _to_key(row: ApiKeyRow) -> ApiKey:
    return ApiKey(row.name, row.role, row.created_at, row.expires_at, row.last_used_at)


def _to_reservation(row: ResourceReservationRow) -> Reservation:
    return Reservation(
        id=row.id,
        job_id=row.job_id,
        attempt_id=row.attempt_id,
        gpu_uuid=row.gpu_uuid,
        reserved_memory_mb=row.reserved_memory_mb,
        exclusive=row.exclusive,
        status=row.status,
        created_at=row.created_at,
        activated_at=row.activated_at,
        released_at=row.released_at,
        group=row.group_name,
        peak_memory_mb=row.peak_memory_mb,
    )


def _to_event(row: JobEventRow) -> JobEvent:
    return JobEvent(
        id=row.id,
        job_id=row.job_id,
        attempt_id=row.attempt_id,
        sequence=row.sequence,
        event_type=EventType(row.event_type),
        payload=row.payload_json,
        created_at=row.created_at,
    )


def _to_log(row: JobLogRow) -> JobLog:
    return JobLog(
        id=row.id,
        job_id=row.job_id,
        attempt_id=row.attempt_id,
        stream=row.stream,
        file_path=row.file_path,
        size_bytes=row.size_bytes,
        created_at=row.created_at,
    )
