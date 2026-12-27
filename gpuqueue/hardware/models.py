"""What a hardware provider reports. ``None`` always means "unknown", never zero."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DiscoveredGPU:
    """A device as currently observed. See ``domain.GPUDevice`` for the persisted record."""

    uuid: str
    index: int
    name: str
    total_memory_mb: int


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    devices: tuple[DiscoveredGPU, ...]
    driver_version: str | None = None
    problems: tuple[str, ...] = ()
    """Devices that exist but could not be identified, so are missing from ``devices``."""


@dataclass(frozen=True, slots=True)
class GPUMetrics:
    used_memory_mb: int | None = None
    free_memory_mb: int | None = None
    gpu_utilization_percent: int | None = None
    memory_utilization_percent: int | None = None
    temperature_celsius: int | None = None
    power_watts: float | None = None
