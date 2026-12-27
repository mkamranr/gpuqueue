"""Statistics about past jobs, calculated from the database."""

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone

from gpuqueue.database import Database
from gpuqueue.domain import JobStatus


@dataclass(frozen=True, slots=True)
class Distribution:
    count: int
    median: float | None
    p95: float | None

    @classmethod
    def of(cls, values: Sequence[float]) -> "Distribution":
        """Use nearest ranks, so that both figures are values that really occurred."""
        ordered = sorted(values)
        if not ordered:
            return cls(0, None, None)
        median, p95 = (ordered[math.ceil(len(ordered) * share) - 1] for share in (0.5, 0.95))
        return cls(len(ordered), median, p95)


@dataclass(frozen=True, slots=True)
class DayOutcomes:
    day: date
    outcomes: Mapping[JobStatus, int]
    """Every terminal status, by the day on which the job ended."""


@dataclass(frozen=True, slots=True)
class Statistics:
    since: datetime
    until: datetime
    days: Sequence[DayOutcomes]
    waits: Distribution
    """Seconds from submission to the start of the first attempt."""
    runs: Distribution
    """Seconds that finished attempts ran."""
    gpu_job_seconds: Mapping[str, float]
    """By GPU UUID. Two jobs sharing a GPU for an hour count as two hours."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


class StatisticsReader:
    def __init__(self, database: Database, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self._database = database
        self._clock = clock

    def read(self, *, days: int, utc_offset: timedelta) -> Statistics:
        """Describe the last ``days`` days, the current one included.

        Days begin at midnight at ``utc_offset``, which is taken to be the same throughout.
        """
        until = self._clock()
        zone = timezone(utc_offset)
        today = until.astimezone(zone).date()
        first = today - timedelta(days=days - 1)
        since = datetime(first.year, first.month, first.day, tzinfo=zone).astimezone(UTC)

        with self._database.read() as uow:
            ended = uow.jobs.list_ended_since(since)
            attempts = uow.attempts.list_run_since(since)

        outcomes = Counter((moment.astimezone(zone).date(), status) for status, moment in ended)
        gpu_job_seconds: defaultdict[str, float] = defaultdict(float)
        for item in attempts:
            if item.gpu_uuid is not None:
                start, end = max(item.started_at, since), item.finished_at or until
                gpu_job_seconds[item.gpu_uuid] += max((end - start).total_seconds(), 0)
        return Statistics(
            since=since,
            until=until,
            days=[
                DayOutcomes(
                    day,
                    {status: outcomes[day, status] for status in JobStatus if status.is_terminal},
                )
                for day in (first + timedelta(days=index) for index in range(days))
            ],
            waits=Distribution.of(
                [
                    max((item.started_at - item.submitted_at).total_seconds(), 0)
                    for item in attempts
                    if item.attempt_number == 1 and item.started_at >= since
                ]
            ),
            runs=Distribution.of(
                [
                    max((item.finished_at - item.started_at).total_seconds(), 0)
                    for item in attempts
                    if item.finished_at is not None
                ]
            ),
            gpu_job_seconds=gpu_job_seconds,
        )
