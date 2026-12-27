"""A provider for a daemon whose own machine must not run jobs."""

from collections.abc import Mapping, Sequence

from gpuqueue.exceptions import HardwareError
from gpuqueue.hardware.models import DiscoveryResult, GPUMetrics


class NoHardwareProvider:
    """Reports that there are no GPUs, whether or not the machine has any."""

    def discover(self) -> DiscoveryResult:
        return DiscoveryResult(())

    def get_metrics(self, device_uuid: str) -> GPUMetrics:
        raise HardwareError(f"GPU '{device_uuid}' cannot be read.")

    def job_environment(self, gpu_uuids: Sequence[str]) -> Mapping[str, str]:
        raise HardwareError("This machine's own GPUs are not used.")

    def close(self) -> None:
        """Nothing to close."""
