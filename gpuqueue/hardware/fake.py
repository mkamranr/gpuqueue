"""A simulated provider for tests.

It is deliberately impossible to select through configuration, so a daemon can never report
invented hardware.
"""

from collections.abc import Mapping, Sequence

from gpuqueue.exceptions import HardwareError, HardwareUnavailableError
from gpuqueue.hardware.base import cuda_environment
from gpuqueue.hardware.models import DiscoveredGPU, DiscoveryResult, GPUMetrics


class FakeHardwareProvider:
    """Reports whatever its public attributes say."""

    def __init__(self) -> None:
        self.devices: dict[str, DiscoveredGPU] = {}
        self.metrics: dict[str, GPUMetrics] = {}
        self.problems: tuple[str, ...] = ()
        self.unavailable_reason: str | None = None
        self.failing_devices: set[str] = set()
        self.closed = False

    def add_gpu(
        self, uuid: str, *, total_memory_mb: int = 24576, used_memory_mb: int = 0
    ) -> DiscoveredGPU:
        device = DiscoveredGPU(uuid, len(self.devices), "Fake GPU", total_memory_mb)
        self.devices[uuid] = device
        self.set_used_memory(uuid, used_memory_mb)
        return device

    def set_used_memory(self, uuid: str, used_memory_mb: int) -> None:
        total = self.devices[uuid].total_memory_mb
        self.metrics[uuid] = GPUMetrics(
            used_memory_mb=used_memory_mb, free_memory_mb=total - used_memory_mb
        )

    def discover(self) -> DiscoveryResult:
        if self.unavailable_reason is not None:
            raise HardwareUnavailableError(self.unavailable_reason)
        return DiscoveryResult(tuple(self.devices.values()), "fake", self.problems)

    def get_metrics(self, device_uuid: str) -> GPUMetrics:
        if device_uuid in self.failing_devices or device_uuid not in self.metrics:
            raise HardwareError(f"GPU '{device_uuid}' cannot be read.")
        return self.metrics[device_uuid]

    def job_environment(self, gpu_uuids: Sequence[str]) -> Mapping[str, str]:
        return cuda_environment(gpu_uuids)

    def close(self) -> None:
        self.closed = True
