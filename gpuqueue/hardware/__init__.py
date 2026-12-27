"""Hardware providers. Nothing outside this package may import a vendor library."""

from gpuqueue.config import GPUConfig
from gpuqueue.hardware.base import HardwareProvider
from gpuqueue.hardware.nvidia import NvidiaNVMLProvider


def create_provider(config: GPUConfig) -> HardwareProvider:
    match config.backend:
        case "nvidia":
            return NvidiaNVMLProvider()


__all__ = ["HardwareProvider", "create_provider"]
