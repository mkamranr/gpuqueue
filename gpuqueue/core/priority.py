"""Queue order."""

import math
from collections.abc import Iterable
from datetime import datetime

from gpuqueue.config import SchedulerConfig
from gpuqueue.domain import Job


def effective_priority(job: Job, *, now: datetime, config: SchedulerConfig) -> float:
    """Return the job's priority, raised one level for every full aging interval it has waited.

    Whole levels matter: a job that has aged into a level ties with new arrivals there and wins the
    tie by being older. With fractional aging, a steady stream of critical jobs that had each waited
    a moment would always stay just ahead of it.
    """
    if not config.aging_enabled:
        return float(job.spec.priority)
    waited = max((now - job.created_at).total_seconds(), 0)
    levels = math.floor(waited / config.aging_interval_seconds)
    return job.spec.priority + min(levels, config.max_aging_bonus)


def order_queue(jobs: Iterable[Job], *, now: datetime, config: SchedulerConfig) -> list[Job]:
    """Sort by effective priority, then oldest first, then by ID so that order is total."""
    return sorted(
        jobs,
        key=lambda job: (
            -effective_priority(job, now=now, config=config),
            job.created_at,
            job.id,
        ),
    )
