"""The boundary between GPUQueue and any particular GPU vendor."""

from typing import Protocol

from gpuqueue.hardware.models import DiscoveryResult, GPUMetrics


class HardwareProvider(Protocol):
    """Reads GPUs. Calls may block, so only the telemetry thread should make them.

    Providers recover by themselves: after a failure, a later ``discover`` must succeed once the
    underlying cause is gone.
    """

    def discover(self) -> DiscoveryResult:
        """List devices. Raises ``HardwareUnavailableError`` if the backend is unusable."""
        ...

    def get_metrics(self, device_uuid: str) -> GPUMetrics:
        """Read one device. Raises ``HardwareError`` if the device cannot be reached."""
        ...

    def close(self) -> None:
        """Release backend resources. Safe to call repeatedly."""
        ...
