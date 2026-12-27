"""Resource requests and reservations."""

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, field_validator

from gpuqueue.domain.enums import ReservationStatus

MB_PER_GB = 1024

GPUIndex = Annotated[StrictInt, Field(ge=0)]
GPUUUID = Annotated[str, StringConstraints(pattern=r"^GPU-[A-Za-z0-9-]+$")]


class ResourceRequest(BaseModel):
    """Resources a job declares it needs: a scheduling contract, not an enforced limit."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    gpu: Literal["auto"] | GPUIndex | GPUUUID | tuple[GPUIndex | GPUUUID, ...] = "auto"
    """``auto``, an index, a UUID, or a list meaning "choose one of these"."""
    vram_gb: float | None = Field(default=None, gt=0)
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

    @property
    def vram_mb(self) -> int | None:
        """Declared VRAM in MB, rounded up. ``None`` means unknown, which is never zero."""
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
