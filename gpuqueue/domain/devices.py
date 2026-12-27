"""GPU devices as persisted by GPUQueue. Live telemetry is deliberately not part of this record."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class GPUDevice:
    uuid: str
    current_index: int
    """Last observed index. It can change across boots, so it is never an identity."""
    name: str
    total_memory_mb: int
    enabled: bool
    last_seen_at: datetime
    worker: str | None = None
    """The worker that has it, or ``None`` for the daemon's own machine."""
