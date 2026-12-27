"""What a runner needs to know about the GPU that its job was given."""

import os
from dataclasses import dataclass

from gpuqueue.config import GPUConfig
from gpuqueue.exceptions import GPUQueueError
from gpuqueue.hardware import create_provider
from gpuqueue.integrations.job import reserved_memory_mb


@dataclass(frozen=True, slots=True)
class MemoryShare:
    """The part of a GPU that was promised to this job."""

    reserved_mb: int
    total_mb: int
    free_mb: int

    @property
    def fraction(self) -> float:
        return min(self.reserved_mb / self.total_mb, 1.0)

    @property
    def leave_free_mb(self) -> int:
        """What is free now and must stay so for others."""
        return max(self.free_mb - self.reserved_mb, 0)


def read_memory_share() -> MemoryShare | None:
    """Return ``None`` if this is not a job, it declared no memory, or the GPU cannot be read."""
    reserved, visible = reserved_memory_mb(), os.environ.get("CUDA_VISIBLE_DEVICES")
    if reserved is None or not visible:
        return None
    provider = create_provider(GPUConfig())
    try:
        uuids = visible.split(",")
        devices = [device for device in provider.discover().devices if device.uuid in uuids]
        if not devices:
            return None
        # Of several, the largest: a fraction of it is within the promise on all of them.
        device = max(devices, key=lambda item: item.total_memory_mb)
        free = provider.get_metrics(device.uuid).free_memory_mb
    except GPUQueueError:
        return None
    finally:
        provider.close()
    if free is None:
        return None
    return MemoryShare(reserved, device.total_memory_mb, free)
