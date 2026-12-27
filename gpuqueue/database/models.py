"""SQLAlchemy table definitions. Rows never leave the database package; see ``repositories``."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from gpuqueue.constants import (
    MAX_GPU_UUID_LENGTH,
    MAX_GROUP_LENGTH,
    MAX_IDEMPOTENCY_KEY_LENGTH,
    MAX_JOB_NAME_LENGTH,
    MAX_KEY_NAME_LENGTH,
    MAX_PROGRESS_MESSAGE_LENGTH,
    MAX_REQUEST_ID_LENGTH,
    MAX_WORKER_NAME_LENGTH,
)
from gpuqueue.database.base import Base, UTCDateTime
from gpuqueue.domain.access import Role
from gpuqueue.domain.enums import (
    AttemptStatus,
    JobStatus,
    LogStream,
    ReservationStatus,
)

_ID = String(36)
_GPU_UUID = String(MAX_GPU_UUID_LENGTH)


def _enum(enum: type[StrEnum]) -> Enum:
    """A plain string column that only accepts, and always returns, members of ``enum``."""
    return Enum(
        enum,
        native_enum=False,
        create_constraint=False,
        length=32,
        values_callable=lambda members: [member.value for member in members],
    )


_ATTEMPT_IN_PROGRESS = text(
    "status NOT IN ({})".format(
        ", ".join(f"'{s.value}'" for s in sorted(AttemptStatus) if s.is_terminal)
    )
)
_RESERVATION_HELD = text(f"status != '{ReservationStatus.RELEASED.value}'")
_EXCLUSIVE_HELD = text(f"exclusive = 1 AND status != '{ReservationStatus.RELEASED.value}'")


class JobRow(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("progress_percent BETWEEN 0 AND 100", name="progress_range"),
        Index(None, "status", "priority", "created_at"),
    )

    id: Mapped[str] = mapped_column(_ID, primary_key=True)
    name: Mapped[str | None] = mapped_column(String(MAX_JOB_NAME_LENGTH))
    group_name: Mapped[str | None] = mapped_column(String(MAX_GROUP_LENGTH), index=True)
    status: Mapped[JobStatus] = mapped_column(_enum(JobStatus), index=True)
    priority: Mapped[int] = mapped_column(index=True)
    command_json: Mapped[list[str]] = mapped_column(JSON)
    working_dir: Mapped[str | None] = mapped_column(Text)
    environment_json: Mapped[dict[str, str]] = mapped_column(JSON)
    resource_spec_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    execution_spec_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    progress_percent: Mapped[float | None]
    progress_message: Mapped[str | None] = mapped_column(String(MAX_PROGRESS_MESSAGE_LENGTH))
    progress_updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    idempotency_key: Mapped[str | None] = mapped_column(
        String(MAX_IDEMPOTENCY_KEY_LENGTH), unique=True, index=True
    )
    request_fingerprint: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    retry_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    submitted_by: Mapped[str | None] = mapped_column(String(MAX_KEY_NAME_LENGTH))


class JobAttemptRow(Base):
    __tablename__ = "job_attempts"
    __table_args__ = (
        UniqueConstraint("job_id", "attempt_number"),
        CheckConstraint("attempt_number >= 1", name="attempt_number_positive"),
        # A job can never have two executions in flight.
        Index(
            "uq_job_attempts_in_progress",
            "job_id",
            unique=True,
            sqlite_where=_ATTEMPT_IN_PROGRESS,
        ),
        Index(None, "status"),
    )

    id: Mapped[str] = mapped_column(_ID, primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    attempt_number: Mapped[int]
    status: Mapped[AttemptStatus] = mapped_column(_enum(AttemptStatus))
    pid: Mapped[int | None]
    pgid: Mapped[int | None]
    process_start_identity: Mapped[str | None] = mapped_column(String(255))
    gpu_uuids_json: Mapped[list[str]] = mapped_column(JSON, server_default="[]")
    exit_code: Mapped[int | None]
    termination_reason: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    error_message: Mapped[str | None] = mapped_column(Text)
    worker: Mapped[str | None] = mapped_column(String(MAX_WORKER_NAME_LENGTH))


class WorkerRow(Base):
    """Kept when a worker is removed, because history refers to it. It then has no token."""

    __tablename__ = "workers"
    __table_args__ = (UniqueConstraint("token_hash"),)

    name: Mapped[str] = mapped_column(String(MAX_WORKER_NAME_LENGTH), primary_key=True)
    token_hash: Mapped[str | None] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    machine_id: Mapped[str | None] = mapped_column(String(64))
    capabilities_json: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))


class GPUDeviceRow(Base):
    __tablename__ = "gpu_devices"
    __table_args__ = (CheckConstraint("total_memory_mb > 0", name="total_memory_positive"),)

    uuid: Mapped[str] = mapped_column(_GPU_UUID, primary_key=True)
    current_index: Mapped[int]
    name: Mapped[str] = mapped_column(String(255))
    total_memory_mb: Mapped[int]
    enabled: Mapped[bool] = mapped_column(default=True)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime)
    worker: Mapped[str | None] = mapped_column(String(MAX_WORKER_NAME_LENGTH))


class ResourceReservationRow(Base):
    __tablename__ = "resource_reservations"
    __table_args__ = (
        CheckConstraint("reserved_memory_mb > 0", name="reserved_memory_positive"),
        # Backstops for the checks in ReservationRepository.create_pending.
        Index(
            "uq_resource_reservations_held_attempt",
            "attempt_id",
            "gpu_uuid",
            unique=True,
            sqlite_where=_RESERVATION_HELD,
        ),
        Index(
            "uq_resource_reservations_held_exclusive_gpu",
            "gpu_uuid",
            unique=True,
            sqlite_where=_EXCLUSIVE_HELD,
        ),
    )

    id: Mapped[str] = mapped_column(_ID, primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    attempt_id: Mapped[str] = mapped_column(ForeignKey("job_attempts.id"), index=True)
    gpu_uuid: Mapped[str] = mapped_column(ForeignKey("gpu_devices.uuid"), index=True)
    reserved_memory_mb: Mapped[int | None]
    """NULL means the requirement is unknown. It must never be read as zero."""
    exclusive: Mapped[bool]
    status: Mapped[ReservationStatus] = mapped_column(_enum(ReservationStatus), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    activated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    released_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    group_name: Mapped[str | None] = mapped_column(String(MAX_GROUP_LENGTH))
    peak_memory_mb: Mapped[int | None]
    """The most that was measured. NULL means never measured."""


class JobEventRow(Base):
    __tablename__ = "job_events"
    __table_args__ = (UniqueConstraint("job_id", "sequence"),)

    id: Mapped[str] = mapped_column(_ID, primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    attempt_id: Mapped[str | None] = mapped_column(ForeignKey("job_attempts.id"))
    sequence: Mapped[int]
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)


class JobLogRow(Base):
    __tablename__ = "job_logs"
    __table_args__ = (
        UniqueConstraint("attempt_id", "stream"),
        CheckConstraint("size_bytes >= 0", name="size_non_negative"),
    )

    id: Mapped[str] = mapped_column(_ID, primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), index=True)
    attempt_id: Mapped[str] = mapped_column(ForeignKey("job_attempts.id"))
    stream: Mapped[LogStream] = mapped_column(_enum(LogStream))
    file_path: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class ApiKeyRow(Base):
    __tablename__ = "api_keys"
    __table_args__ = (UniqueConstraint("key_hash"),)

    name: Mapped[str] = mapped_column(String(MAX_KEY_NAME_LENGTH), primary_key=True)
    key_hash: Mapped[str] = mapped_column(String(64))
    role: Mapped[Role] = mapped_column(_enum(Role))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class AuditRow(Base):
    """What was changed through the API, and by which key. Rows are only ever added."""

    __tablename__ = "audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime)
    actor: Mapped[str] = mapped_column(String(MAX_KEY_NAME_LENGTH), index=True)
    role: Mapped[Role] = mapped_column(_enum(Role))
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str | None] = mapped_column(String(MAX_GPU_UUID_LENGTH), index=True)
    request_id: Mapped[str | None] = mapped_column(String(MAX_REQUEST_ID_LENGTH))


class SystemSettingRow(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)
