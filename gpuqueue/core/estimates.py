"""Estimating how much memory a job needs from what earlier runs of it used."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from gpuqueue.domain.resources import MB_PER_GB

RUNS_CONSIDERED: Final = 20
_MIN_RUNS: Final = 3
_HEADROOM: Final = 1.1
"""For peaks between two samples, and for ordinary variation."""
_MIN_HEADROOM_MB: Final = 256


@dataclass(frozen=True, slots=True)
class MemoryEstimate:
    runs: int
    """How many measured runs it is based on."""
    highest_peak_mb: int | None
    vram_gb: float | None
    """What to declare per GPU. ``None`` if there are too few runs to say."""


def estimate_memory(peaks_mb: Sequence[int]) -> MemoryEstimate:
    """Allow for the most that any run used: needing more than declared harms other jobs."""
    if not peaks_mb:
        return MemoryEstimate(0, None, None)
    highest = max(peaks_mb)
    if len(peaks_mb) < _MIN_RUNS:
        return MemoryEstimate(len(peaks_mb), highest, None)
    needed_mb = max(highest * _HEADROOM, highest + _MIN_HEADROOM_MB)
    return MemoryEstimate(len(peaks_mb), highest, math.ceil(needed_mb / MB_PER_GB * 10) / 10)
