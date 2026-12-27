"""Resource requests and reservations."""

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Final, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from gpuqueue.constants import MAX_GPUS_PER_JOB
from gpuqueue.domain.enums import Placement, ReservationStatus
from gpuqueue.domain.workers import WORKER_NAME_PATTERN

MB_PER_GB = 1024

GPUIndex = Annotated[StrictInt, Field(ge=0)]
GPU_UUID_PATTERN: Final = r"^GPU-[A-Za-z0-9-]+$"
GPUUUID = Annotated[str, StringConstraints(pattern=GPU_UUID_PATTERN)]


class ResourceRequest(BaseModel):
    """Resources a job declares it needs: a scheduling contract, not an enforced limit."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    gpu: Literal["auto"] | GPUIndex | GPUUUID | tuple[GPUIndex | GPUUUID, ...] = "auto"
    """``auto``, an index, a UUID, or a list meaning "choose from these"."""
    gpu_count: int = Field(default=1, ge=1, le=MAX_GPUS_PER_JOB)
    """How many GPUs the job uses at once. It starts when it can have all of them."""
    vram_gb: float | None = Field(default=None, gt=0)
    """Per GPU."""
    placement: Placement = Placement.ANY
    """Where to run in relation to jobs of the same group."""
    worker: str | None = Field(default=None, pattern=WORKER_NAME_PATTERN)
    """The machine to run on: a worker's name, ``local`` for the daemon's own, or ``any``.

    ``None`` means "use the server default". An index in ``gpu`` counts on the chosen machine.
    """
    cpu_cores: int | None = Field(default=None, gt=0)
    system_ram_gb: float | None = Field(default=None, gt=0)
    exclusive: bool = False

    @field_validator("gpu")
    @classmethod
    def _check_list(cls, value: object) -> object:
        if isinstance(value, tuple):
            if not value:
                raise ValueError("a GPU list must not be empty")
            if len(set(value)) != len(value):
                raise ValueError("a GPU list must not contain duplicates")
        return value

    @model_validator(mode="after")
    def _check_count(self) -> Self:
        if self.gpu != "auto":
            named = len(self.gpu) if isinstance(self.gpu, tuple) else 1
            if self.gpu_count > named:
                raise ValueError(f"gpu_count is {self.gpu_count}, but gpu names only {named}")
        return self

    @property
    def vram_mb(self) -> int | None:
        """Declared VRAM per GPU in MB, rounded up. ``None`` means unknown, which is never zero."""
        return None if self.vram_gb is None else math.ceil(self.vram_gb * MB_PER_GB)

    @property
    def requires_whole_gpu(self) -> bool:
        """Whether no other job may share the GPU, by request or because the need is unknown."""
        return self.exclusive or self.vram_gb is None


@dataclass(frozen=True, slots=True)
class Reservation:
    """GPUQueue's accounting record for an attempt's claim on one GPU."""

    id: str
    job_id: str
    attempt_id: str
    gpu_uuid: str
    reserved_memory_mb: int | None
    exclusive: bool
    status: ReservationStatus
    created_at: datetime
    activated_at: datetime | None
    """When the process was confirmed running. Telemetry sampled later can see its memory."""
    released_at: datetime | None
    group: str | None = None
    """The job's group."""
    peak_memory_mb: int | None = None
    """The most memory its processes were seen using. ``None`` if that could not be measured."""
