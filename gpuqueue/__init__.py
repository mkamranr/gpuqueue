"""GPUQueue: a local-first GPU workload scheduler."""

__version__ = "0.1.0rc1"

from gpuqueue.sdk import GPUQueue

__all__ = ["GPUQueue", "__version__"]
