"""Helpers for a PyTorch program that runs as a job."""

import math
from typing import Final

import torch

from gpuqueue.integrations.job import reserved_memory_mb

_BYTES_PER_MB: Final = 1024 * 1024


def limit_memory(*, overhead_mb: int = 512) -> int | None:
    """Keep PyTorch within the memory that the job declared, and return the limit in MB.

    Beyond it, PyTorch raises ``torch.cuda.OutOfMemoryError`` in this job, instead of taking memory
    that was promised to others. ``overhead_mb`` is left for what a CUDA process needs besides
    PyTorch's own allocations. Memory that other libraries allocate themselves is not limited.

    Call it before using the GPU. Returns ``None``, and limits nothing, without a GPU or a
    declaration.
    """
    reserved = reserved_memory_mb()
    if reserved is None or not torch.cuda.is_available():
        return None
    limit = reserved - overhead_mb
    if limit <= 0:
        raise ValueError(f"the job declared {reserved} MB, which only covers the overhead")
    total: int = torch.cuda.get_device_properties(0).total_memory
    torch.cuda.set_per_process_memory_fraction(min(limit * _BYTES_PER_MB / total, 1.0), 0)
    return limit


def suggest_vram_gb(*, overhead_mb: int = 512, headroom: float = 0.1) -> float | None:
    """Return a value for ``--vram``, from the most memory that PyTorch has held so far.

    Call it at the end of a typical run. Other inputs can need more.
    """
    if not torch.cuda.is_available():
        return None
    peak: int = torch.cuda.max_memory_reserved(0)
    needed_mb = peak / _BYTES_PER_MB * (1 + headroom) + overhead_mb
    return math.ceil(needed_mb / 1024 * 10) / 10
