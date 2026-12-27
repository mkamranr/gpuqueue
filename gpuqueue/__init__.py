"""GPUQueue: a local-first GPU workload scheduler."""

__version__ = "1.0.0rc1"

from gpuqueue.sdk import GPUQueue

__all__ = ["GPUQueue", "__version__"]
