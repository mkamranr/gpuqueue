"""Counters kept in memory since the daemon started."""

import threading
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from gpuqueue.domain import AttemptStatus


@dataclass(frozen=True, slots=True)
class DurationSummary:
    count: int = 0
    total_seconds: float = 0.0
    max_seconds: float = 0.0
    last_seconds: float | None = None

    def add(self, seconds: float) -> "DurationSummary":
        return DurationSummary(
            count=self.count + 1,
            total_seconds=self.total_seconds + seconds,
            max_seconds=max(self.max_seconds, seconds),
            last_seconds=seconds,
        )


@dataclass(frozen=True, slots=True)
class RuntimeSnapshot:
    started_at: datetime
    scheduler_cycles: DurationSummary
    scheduler_failed_cycles: int
    scheduling_delays: DurationSummary
    execution_durations: DurationSummary
    finished_attempts: Mapping[AttemptStatus, int]
    recovered_attempts: int
    surviving_attempts: int


class RuntimeMetrics:
    """Collects measurements from any thread."""

    def __init__(self, *, started_at: datetime | None = None) -> None:
        self._lock = threading.Lock()
        self._started_at = started_at or datetime.now(UTC)
        self._cycles = DurationSummary()
        self._failed_cycles = 0
        self._delays = DurationSummary()
        self._executions = DurationSummary()
        self._finished: Counter[AttemptStatus] = Counter()
        self._recovered = 0
        self._surviving = 0

    def scheduler_cycle(self, seconds: float, *, failed: bool) -> None:
        with self._lock:
            self._cycles = self._cycles.add(seconds)
            self._failed_cycles += failed

    def scheduling_delay(self, seconds: float) -> None:
        with self._lock:
            self._delays = self._delays.add(max(seconds, 0.0))

    def attempt_finished(self, status: AttemptStatus, *, seconds: float | None) -> None:
        """``seconds`` is ``None`` if no process ever ran."""
        with self._lock:
            self._finished[status] += 1
            if seconds is not None:
                self._executions = self._executions.add(seconds)

    def attempt_recovered(self) -> None:
        with self._lock:
            self._recovered += 1

    def set_surviving_attempts(self, count: int) -> None:
        with self._lock:
            self._surviving = count

    def snapshot(self) -> RuntimeSnapshot:
        with self._lock:
            return RuntimeSnapshot(
                started_at=self._started_at,
                scheduler_cycles=self._cycles,
                scheduler_failed_cycles=self._failed_cycles,
                scheduling_delays=self._delays,
                execution_durations=self._executions,
                finished_attempts={
                    status: self._finished[status] for status in AttemptStatus if status.is_terminal
                },
                recovered_attempts=self._recovered,
                surviving_attempts=self._surviving,
            )
