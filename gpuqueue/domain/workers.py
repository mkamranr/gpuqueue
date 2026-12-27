"""Workers: other machines that run jobs for this daemon."""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

LOCAL_WORKER: Final = "local"
"""The daemon's own machine, which is not a worker but can be asked for like one."""

ANY_WORKER: Final = "any"

WORKER_NAME_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"


def validate_worker_name(name: str) -> str:
    """Return ``name`` if a worker may be called that."""
    if not re.fullmatch(WORKER_NAME_PATTERN, name):
        raise ValueError(
            "a worker's name must consist of up to 64 letters, digits, dots, hyphens, and "
            "underscores, and start with a letter or digit"
        )
    if name.lower() in (LOCAL_WORKER, ANY_WORKER):
        raise ValueError(f"'{name}' has a special meaning and cannot be a worker's name")
    return name


class WorkerCapabilities(BaseModel):
    """What a worker says about its machine. Its GPUs are recorded separately."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    version: str = Field(max_length=64)
    """Of GPUQueue."""
    hostname: str = Field(max_length=255)
    platform: str = Field(max_length=255)
    python_version: str = Field(max_length=64)
    cpu_count: int | None = Field(default=None, gt=0)
    memory_mb: int | None = Field(default=None, gt=0)


@dataclass(frozen=True, slots=True)
class Worker:
    name: str
    enabled: bool
    """Whether new jobs may be assigned to its GPUs."""
    created_at: datetime
    last_seen_at: datetime | None
    machine_id: str | None
    """Identifies the machine that last connected."""
    capabilities: WorkerCapabilities | None
