"""Immutable telemetry snapshots, safe to share between threads."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from gpuqueue.hardware.models import DiscoveredGPU, GPUMetrics


@dataclass(frozen=True, slots=True)
class DeviceSnapshot:
    device: DiscoveredGPU
    metrics: GPUMetrics | None
    """``None`` if the device could not be read; ``error`` then says why."""
    error: str | None = None


@dataclass(frozen=True, slots=True)
class HardwareSnapshot:
    """The outcome of one telemetry cycle, including a failed one."""

    sampled_at: datetime
    devices: tuple[DeviceSnapshot, ...] = ()
    driver_version: str | None = None
    backend_error: str | None = None
    """Set if the backend was unusable, in which case nothing is known about any device."""
    problems: tuple[str, ...] = ()

    def get(self, device_uuid: str) -> DeviceSnapshot | None:
        return next((item for item in self.devices if item.device.uuid == device_uuid), None)


class Freshness(StrEnum):
    NONE = "none"
    """No cycle has finished yet."""
    FRESH = "fresh"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class TelemetryState:
    """The latest snapshot of a machine and whether it is recent enough to act on."""

    freshness: Freshness
    snapshot: HardwareSnapshot | None
    workers: tuple["WorkerTelemetry", ...] = ()
    """The same for every worker, if this is the daemon's own machine."""

    def of(self, worker: str | None) -> "TelemetryState":
        """Return the state of one machine: a worker, or with ``None`` the daemon's own."""
        if worker is None:
            return self
        found = next((item.state for item in self.workers if item.name == worker), None)
        return found or TelemetryState(Freshness.NONE, None)


@dataclass(frozen=True, slots=True)
class WorkerTelemetry:
    name: str
    enabled: bool
    state: TelemetryState
