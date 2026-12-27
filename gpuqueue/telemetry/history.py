"""Recent telemetry, kept in memory for charts. It never influences scheduling."""

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from gpuqueue.hardware.models import GPUMetrics
from gpuqueue.telemetry.snapshots import HardwareSnapshot

HISTORY_LENGTH: Final = timedelta(hours=1)
SAMPLE_INTERVAL: Final = timedelta(seconds=10)


@dataclass(frozen=True, slots=True)
class HistorySample:
    sampled_at: datetime
    metrics: Mapping[str, GPUMetrics]
    """By GPU UUID. A GPU that could not be read is missing."""


class TelemetryHistory:
    """The last hour, thinned to one snapshot in ten seconds. A restart clears it."""

    def __init__(self) -> None:
        # One writer. Readers copy it, which is atomic for a deque.
        self._samples: deque[HistorySample] = deque(maxlen=HISTORY_LENGTH // SAMPLE_INTERVAL + 1)

    def record(self, snapshot: HardwareSnapshot) -> None:
        """Keep a snapshot, including a failed one, unless the last is too recent."""
        if self._samples:
            elapsed = snapshot.sampled_at - self._samples[-1].sampled_at
            # Negative if the clock was set back, which must not stop the recording.
            if timedelta(0) <= elapsed < SAMPLE_INTERVAL:
                return
        self._samples.append(
            HistorySample(
                snapshot.sampled_at,
                {
                    item.device.uuid: item.metrics
                    for item in snapshot.devices
                    if item.metrics is not None
                },
            )
        )

    def since(self, moment: datetime) -> Sequence[HistorySample]:
        return [sample for sample in self._samples.copy() if sample.sampled_at >= moment]
