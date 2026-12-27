from datetime import datetime, timedelta

import pytest

from gpuqueue.config import SchedulerConfig
from gpuqueue.core.priority import effective_priority, order_queue
from gpuqueue.domain import Job, JobPriority, JobSpec, JobStatus

CONFIG = SchedulerConfig()  # One level per 300 seconds, at most 3.


def job(created_at: datetime, priority: JobPriority = JobPriority.NORMAL, id: str = "a") -> Job:
    return Job(
        id=id,
        spec=JobSpec(command=("x",), priority=priority),
        status=JobStatus.QUEUED,
        progress_percent=None,
        progress_message=None,
        progress_updated_at=None,
        result=None,
        error_message=None,
        created_at=created_at,
        updated_at=created_at,
        started_at=None,
        finished_at=None,
        retry_at=None,
    )


@pytest.mark.parametrize(
    ("waited", "expected"), [(0, 1), (299, 1), (300, 2), (899, 3), (900, 4), (10**6, 4), (-60, 1)]
)
def test_aging_adds_whole_levels_up_to_a_limit(now: datetime, waited: int, expected: float) -> None:
    subject = job(now - timedelta(seconds=waited))
    assert effective_priority(subject, now=now, config=CONFIG) == expected


def test_aging_is_configurable(now: datetime) -> None:
    old = job(now - timedelta(hours=1))
    assert effective_priority(old, now=now, config=SchedulerConfig(aging_enabled=False)) == 1
    fast = SchedulerConfig(aging_interval_seconds=1, max_aging_bonus=0.5)
    assert effective_priority(old, now=now, config=fast) == 1.5


def test_order_is_priority_then_age_then_id(now: datetime) -> None:
    jobs = [
        job(now, JobPriority.LOW, "low"),
        job(now, id="tie-b"),
        job(now, id="tie-a"),
        job(now - timedelta(seconds=1), id="older"),
        job(now, JobPriority.CRITICAL, "critical"),
    ]
    ordered = [item.id for item in order_queue(jobs, now=now, config=CONFIG)]
    assert ordered == ["critical", "older", "tie-a", "tie-b", "low"]
    assert [i.id for i in order_queue(jobs[::-1], now=now, config=CONFIG)] == ordered


def test_old_low_job_beats_critical_jobs_that_have_waited_briefly(now: datetime) -> None:
    """A continuous stream of critical jobs must not starve it."""
    low = job(now - timedelta(seconds=900), JobPriority.LOW, "low")
    stream = [
        job(now - timedelta(seconds=waited), JobPriority.CRITICAL, f"critical-{waited}")
        for waited in (0, 1, 299)
    ]
    assert order_queue([*stream, low], now=now, config=CONFIG)[0].id == "low"
