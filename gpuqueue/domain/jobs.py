"""Jobs, attempts, and log metadata."""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    WithJsonSchema,
    field_serializer,
    field_validator,
)

from gpuqueue.constants import (
    MAX_COMMAND_BYTES,
    MAX_ENVIRONMENT_BYTES,
    MAX_JOB_NAME_LENGTH,
    MAX_METADATA_BYTES,
)
from gpuqueue.domain.enums import AttemptStatus, JobPriority, JobStatus, LogStream
from gpuqueue.domain.resources import ResourceRequest

_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ExecutionPolicy(BaseModel):
    """How a job is run. ``None`` means "use the server default"."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    timeout_seconds: int | None = Field(default=None, gt=0)
    retries: int = Field(default=0, ge=0)
    termination_grace_seconds: float | None = Field(default=None, ge=0)


class JobSpec(BaseModel):
    """What the user asked to run.

    This validates structure only. Rules that depend on the host or on server policy (whether the
    working directory exists, retry limits, unbounded VRAM) belong to job submission.
    """

    # hide_input_in_errors: rejected input can contain credentials and must not reach logs.
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    command: tuple[str, ...] = Field(min_length=1)
    name: str | None = Field(default=None, min_length=1, max_length=MAX_JOB_NAME_LENGTH)
    working_dir: str | None = None
    resources: ResourceRequest = ResourceRequest()
    priority: Annotated[
        JobPriority,
        WithJsonSchema({"type": "string", "enum": [member.label for member in JobPriority]}),
    ] = Field(default=JobPriority.NORMAL, json_schema_extra={"default": "normal"})
    execution: ExecutionPolicy = ExecutionPolicy()
    environment: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("priority", mode="before")
    @classmethod
    def _parse_priority(cls, value: object) -> object:
        if isinstance(value, JobPriority):
            return value
        if isinstance(value, str):
            return JobPriority.from_label(value)
        raise ValueError("priority must be a name such as 'normal'")

    @field_serializer("priority")
    def _serialize_priority(self, value: JobPriority) -> str:
        return value.label

    @field_validator("command")
    @classmethod
    def _check_command(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value[0].strip():
            raise ValueError("the executable must not be blank")
        if any("\0" in argument for argument in value):
            raise ValueError("arguments must not contain NUL characters")
        if sum(len(argument.encode()) for argument in value) > MAX_COMMAND_BYTES:
            raise ValueError(f"must not exceed {MAX_COMMAND_BYTES} bytes in total")
        return value

    @field_validator("working_dir")
    @classmethod
    def _check_working_dir(cls, value: str | None) -> str | None:
        if value is not None and (not value.startswith("/") or "\0" in value):
            raise ValueError("must be an absolute path")
        return value

    @field_validator("environment")
    @classmethod
    def _check_environment(cls, value: dict[str, str]) -> dict[str, str]:
        for name, content in value.items():
            if not _ENV_NAME.fullmatch(name):
                raise ValueError(f"{name!r} is not a valid environment variable name")
            if "\0" in content:
                raise ValueError(f"the value of {name} must not contain NUL characters")
        if sum(len(f"{k}={v}".encode()) for k, v in value.items()) > MAX_ENVIRONMENT_BYTES:
            raise ValueError(f"must not exceed {MAX_ENVIRONMENT_BYTES} bytes in total")
        return value

    @field_validator("metadata")
    @classmethod
    def _check_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            # ensure_ascii=False also rejects lone surrogates, which could never be sent back.
            size = len(json.dumps(value, allow_nan=False, ensure_ascii=False).encode())
        except (TypeError, ValueError, RecursionError):
            raise ValueError("must be a JSON object") from None
        if size > MAX_METADATA_BYTES:
            raise ValueError(f"must not exceed {MAX_METADATA_BYTES} bytes when encoded as JSON")
        return value


@dataclass(frozen=True, slots=True)
class Job:
    """A durable request to run one command. Its ID is stable across retries."""

    id: str
    spec: JobSpec
    status: JobStatus
    progress_percent: float | None
    progress_message: str | None
    progress_updated_at: datetime | None
    result: dict[str, Any] | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    retry_at: datetime | None
    """When a job in ``RETRY_WAIT`` is queued again."""


@dataclass(frozen=True, slots=True)
class JobAttempt:
    """One execution of a job."""

    id: str
    job_id: str
    attempt_number: int
    status: AttemptStatus
    gpu_uuid: str | None
    pid: int | None
    pgid: int | None
    process_start_identity: str | None
    """Distinguishes this process from a later one that reuses its PID."""
    exit_code: int | None
    termination_reason: str | None
    error_message: str | None
    started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class JobLog:
    """Metadata for one captured stream. Contents live on disk, never in the database."""

    id: str
    job_id: str
    attempt_id: str
    stream: LogStream
    file_path: str
    """Path relative to the configured log directory."""
    size_bytes: int
    created_at: datetime


def validate_log_path(path: str) -> str:
    """Return ``path`` if it is relative and cannot escape the log directory."""
    pure = PurePosixPath(path)
    if not pure.parts or pure.is_absolute() or ".." in pure.parts or "\0" in path:
        raise ValueError("log paths must be relative and stay inside the log directory")
    return str(pure)
