"""The boundary between GPUQueue and any particular GPU vendor."""

from collections.abc import Mapping, Sequence
from typing import Protocol

from gpuqueue.hardware.models import DiscoveryResult, GPUMetrics


class HardwareProvider(Protocol):
    """Reads GPUs. Calls may block, so only the telemetry thread makes them, unless noted.

    Providers recover by themselves: after a failure, a later ``discover`` must succeed once the
    underlying cause is gone.
    """

    def discover(self) -> DiscoveryResult:
        """List devices. Raises ``HardwareUnavailableError`` if the backend is unusable."""
        ...

    def get_metrics(self, device_uuid: str) -> GPUMetrics:
        """Read one device. Raises ``HardwareError`` if the device cannot be reached."""
        ...

    def job_environment(self, gpu_uuids: Sequence[str]) -> Mapping[str, str]:
        """Return the variables that make a program use these GPUs and no others.

        Called from other threads, and while the GPUs may not be readable. If it raises, the job
        fails.
        """
        ...

    def close(self) -> None:
        """Release backend resources. Safe to call repeatedly."""
        ...


def cuda_environment(gpu_uuids: Sequence[str]) -> dict[str, str]:
    # By UUID, so that CUDA's own device ordering is irrelevant.
    return {"CUDA_VISIBLE_DEVICES": ",".join(gpu_uuids)}
