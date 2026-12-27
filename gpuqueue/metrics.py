"""Counters kept in memory since the daemon started."""

import threading
import time
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal, get_args

from gpuqueue.domain import AttemptStatus

FAST: Final = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
"""Bounds, in seconds, for what the daemon does itself."""

SLOW: Final = (1.0, 5.0, 15.0, 60.0, 300.0, 900.0, 3600.0, 10800.0, 21600.0, 43200.0, 86400.0)
"""Bounds, in seconds, for how long jobs wait and run."""

NotificationResult = Literal["delivered", "failed", "dropped"]
NOTIFICATION_RESULTS: Final[tuple[NotificationResult, ...]] = get_args(NotificationResult)


@dataclass(frozen=True, slots=True)
class DurationSummary:
    bounds: tuple[float, ...] = FAST
    counts: tuple[int, ...] = (0,) * (len(FAST) + 1)
    """How many were above the previous bound and up to this one. The last has no bound."""
    count: int = 0
    total_seconds: float = 0.0
    max_seconds: float = 0.0
    last_seconds: float | None = None

    @classmethod
    def empty(cls, bounds: tuple[float, ...]) -> "DurationSummary":
        return cls(bounds, (0,) * (len(bounds) + 1))

    def add(self, seconds: float) -> "DurationSummary":
        position = bisect_left(self.bounds, seconds)
        return DurationSummary(
            bounds=self.bounds,
            counts=(
                *self.counts[:position],
                self.counts[position] + 1,
                *self.counts[position + 1 :],
            ),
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
    requests: Mapping[tuple[str, str, int], int]
    """By method, route, and status."""
    request_durations: Mapping[tuple[str, str], DurationSummary]
    """By method and route."""
    notifications: Mapping[tuple[str, str], int]
    """By notifier and result."""


class RuntimeMetrics:
    """Collects measurements from any thread."""

    def __init__(
        self,
        *,
        started_at: datetime | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lock = threading.Lock()
        self._monotonic = monotonic
        self._scheduler_seen: float | None = None
        self._started_at = started_at or datetime.now(UTC)
        self._cycles = DurationSummary()
        self._failed_cycles = 0
        self._delays = DurationSummary.empty(SLOW)
        self._executions = DurationSummary.empty(SLOW)
        self._finished: Counter[AttemptStatus] = Counter()
        self._recovered = 0
        self._surviving = 0
        self._requests: Counter[tuple[str, str, int]] = Counter()
        self._request_durations: dict[tuple[str, str], DurationSummary] = {}
        self._notifications: Counter[tuple[str, str]] = Counter()

    def scheduler_started(self) -> None:
        with self._lock:
            self._scheduler_seen = self._monotonic()

    def scheduler_silence(self) -> float | None:
        """Return the seconds since the scheduler started or last completed a cycle."""
        with self._lock:
            seen = self._scheduler_seen
        return None if seen is None else max(self._monotonic() - seen, 0.0)

    def request_handled(self, method: str, route: str, status: int, *, seconds: float) -> None:
        with self._lock:
            self._requests[method, route, status] += 1
            summary = self._request_durations.get((method, route), DurationSummary())
            self._request_durations[method, route] = summary.add(seconds)

    def notification(self, notifier: str, result: NotificationResult) -> None:
        with self._lock:
            self._notifications[notifier, result] += 1

    def scheduler_cycle(self, seconds: float, *, failed: bool) -> None:
        with self._lock:
            self._cycles = self._cycles.add(seconds)
            self._failed_cycles += failed
            if not failed:
                self._scheduler_seen = self._monotonic()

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
                requests=dict(self._requests),
                request_durations=dict(self._request_durations),
                notifications=dict(self._notifications),
            )
