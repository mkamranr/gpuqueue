"""Job, attempt, and events must always change together."""

import itertools
from datetime import datetime, timedelta

import pytest

from gpuqueue.core import JobLifecycle, Outcome
from gpuqueue.database import Database, UnitOfWork
from gpuqueue.domain import (
    AttemptStatus,
    EventType,
    Job,
    JobSpec,
    JobStatus,
    ReservationStatus,
    ResourceRequest,
)
from gpuqueue.exceptions import ConflictError, InvalidTransitionError, StaleStateError

SPEC = JobSpec(command=("python", "a.py"), resources=ResourceRequest(vram_gb=1))
GPU = "GPU-a"

# How to bring a new job to each state.
ROUTES: dict[JobStatus, list[JobStatus]] = {
    JobStatus.QUEUED: [],
    JobStatus.WAITING: [JobStatus.WAITING],
    JobStatus.SCHEDULED: [JobStatus.SCHEDULED],
    JobStatus.STARTING: [JobStatus.SCHEDULED, JobStatus.STARTING],
}
ROUTES[JobStatus.RUNNING] = [*ROUTES[JobStatus.STARTING], JobStatus.RUNNING]
ROUTES[JobStatus.CANCELLING] = [*ROUTES[JobStatus.RUNNING], JobStatus.CANCELLING]
ROUTES[JobStatus.COMPLETED] = [*ROUTES[JobStatus.RUNNING], JobStatus.COMPLETED]
ROUTES[JobStatus.FAILED] = [*ROUTES[JobStatus.RUNNING], JobStatus.FAILED]
ROUTES[JobStatus.TIMED_OUT] = [*ROUTES[JobStatus.RUNNING], JobStatus.TIMED_OUT]
ROUTES[JobStatus.INTERRUPTED] = [*ROUTES[JobStatus.RUNNING], JobStatus.INTERRUPTED]
ROUTES[JobStatus.CANCELLED] = [*ROUTES[JobStatus.CANCELLING], JobStatus.CANCELLED]
ROUTES[JobStatus.PAUSING] = [*ROUTES[JobStatus.RUNNING], JobStatus.PAUSING]
ROUTES[JobStatus.PAUSED] = [*ROUTES[JobStatus.PAUSING], JobStatus.PAUSED]
ROUTES[JobStatus.RETRY_WAIT] = [*ROUTES[JobStatus.FAILED], JobStatus.RETRY_WAIT]


def add_gpu(uow: UnitOfWork, now: datetime, uuid: str = GPU) -> None:
    uow.gpus.upsert(uuid=uuid, current_index=0, name="Test", total_memory_mb=24576, now=now)


def bring_to(uow: UnitOfWork, now: datetime, status: JobStatus) -> Job:
    add_gpu(uow, now)
    lifecycle = JobLifecycle(uow, now=now)
    job = lifecycle.submit(SPEC)
    for target in ROUTES[status]:
        if target is JobStatus.SCHEDULED:
            job, _ = lifecycle.schedule(job.id, expected=job.status, gpu_uuids=[GPU])
        else:
            job = lifecycle.advance(job.id, expected=job.status, target=target)
    return job


def event_types(uow: UnitOfWork, job_id: str) -> list[EventType]:
    return [event.event_type for event in uow.events.list_for_job(job_id).items]


@pytest.mark.parametrize("status", list(JobStatus))
def test_attempt_and_events_match_the_job(
    database: Database, now: datetime, status: JobStatus
) -> None:
    with database.write() as uow:
        job = bring_to(uow, now, status)
        assert job.status is status

        events = uow.events.list_for_job(job.id).items
        assert events[0].event_type is EventType.JOB_SUBMITTED
        trail = [JobStatus.QUEUED, *ROUTES[status]]
        assert [(e.payload["from"], e.payload["to"]) for e in events[2:] if "to" in e.payload] == [
            (a.value, b.value) for a, b in itertools.pairwise(trail)
        ]

        attempt = uow.attempts.latest_for_job(job.id)
        if JobStatus.SCHEDULED not in ROUTES[status]:
            assert attempt is None
        else:
            assert attempt is not None
            assert attempt.gpu_uuid == GPU
            expected = "FAILED" if status is JobStatus.RETRY_WAIT else status.value
            assert attempt.status.value == expected


def test_outcome_reaches_job_attempt_and_event(database: Database, now: datetime) -> None:
    with database.write() as uow:
        job = bring_to(uow, now, JobStatus.RUNNING)
        failed = JobLifecycle(uow, now=now).advance(
            job.id,
            expected=JobStatus.RUNNING,
            target=JobStatus.FAILED,
            outcome=Outcome(exit_code=3, termination_reason="exit", error_message="exit code 3"),
        )
        attempt = uow.attempts.latest_for_job(job.id)
        event, released = uow.events.list_for_job(job.id).items[-2:]
    assert failed.error_message == "exit code 3"
    assert attempt is not None
    assert (attempt.exit_code, attempt.error_message) == (3, "exit code 3")
    assert event.attempt_id == attempt.id
    assert released.event_type is EventType.RESOURCE_RELEASED
    assert event.payload == {
        "exit_code": 3,
        "termination_reason": "exit",
        "from": "RUNNING",
        "to": "FAILED",
    }


def test_retry_creates_a_second_attempt_and_clears_progress(
    database: Database, now: datetime
) -> None:
    with database.write() as uow:
        job = bring_to(uow, now, JobStatus.RUNNING)
        uow.jobs.set_progress(job.id, percent=80, message="almost", now=now)
        lifecycle = JobLifecycle(uow, now=now)
        path = [JobStatus.RUNNING, JobStatus.FAILED, JobStatus.RETRY_WAIT, JobStatus.QUEUED]
        for expected, target in itertools.pairwise(path):
            job = lifecycle.advance(job.id, expected=expected, target=target)
        assert (job.progress_percent, job.progress_message, job.progress_updated_at) == (
            None,
            None,
            None,
        )
        add_gpu(uow, now, "GPU-b")
        _, second = lifecycle.schedule(job.id, expected=JobStatus.QUEUED, gpu_uuids=["GPU-b"])
        attempts = uow.attempts.list_for_job(job.id)
    assert second.attempt_number == 2
    assert [a.status for a in attempts] == [AttemptStatus.FAILED, AttemptStatus.SCHEDULED]


def test_refused_changes_leave_no_trace(database: Database, now: datetime) -> None:
    with database.write() as uow:
        job = bring_to(uow, now, JobStatus.RUNNING)
        before = event_types(uow, job.id)
        lifecycle = JobLifecycle(uow, now=now)
        with pytest.raises(InvalidTransitionError):
            lifecycle.advance(job.id, expected=JobStatus.RUNNING, target=JobStatus.QUEUED)
        with pytest.raises(StaleStateError):
            lifecycle.advance(job.id, expected=JobStatus.STARTING, target=JobStatus.RUNNING)
        with pytest.raises(StaleStateError):
            lifecycle.schedule(job.id, expected=JobStatus.QUEUED, gpu_uuids=[GPU])
        assert uow.jobs.get(job.id) == job
        assert event_types(uow, job.id) == before
        assert len(uow.attempts.list_for_job(job.id)) == 1


def test_misuse_is_rejected(database: Database, now: datetime) -> None:
    with database.write() as uow:
        job = bring_to(uow, now, JobStatus.QUEUED)
        lifecycle = JobLifecycle(uow, now=now)
        with pytest.raises(ValueError, match="use schedule"):
            lifecycle.advance(job.id, expected=JobStatus.QUEUED, target=JobStatus.SCHEDULED)
        with pytest.raises(ValueError, match="terminal"):
            lifecycle.advance(
                job.id, expected=JobStatus.QUEUED, target=JobStatus.WAITING, outcome=Outcome()
            )


@pytest.mark.parametrize("status", list(JobStatus))
def test_cancellation_from_every_state(
    database: Database, now: datetime, status: JobStatus
) -> None:
    immediate = {JobStatus.QUEUED, JobStatus.WAITING, JobStatus.RETRY_WAIT, JobStatus.PAUSED}
    with database.write() as uow:
        job = bring_to(uow, now, status)
        before = event_types(uow, job.id)
        lifecycle = JobLifecycle(uow, now=now)
        if status.is_terminal:
            with pytest.raises(ConflictError, match="already finished"):
                lifecycle.request_cancellation(job.id)
            assert event_types(uow, job.id) == before
            return

        result = lifecycle.request_cancellation(job.id)
        added = event_types(uow, job.id)[len(before) :]
        if status is JobStatus.CANCELLING:
            assert (result, added) == (job, [])
        elif status in immediate:
            assert result.status is JobStatus.CANCELLED
            assert result.finished_at == now
            assert added == [EventType.JOB_CANCELLED]
        else:
            # A process may exist, so the job must not claim to be cancelled.
            assert result.status is JobStatus.CANCELLING
            assert result.finished_at is None
            attempt = uow.attempts.latest_for_job(job.id)
            assert attempt is not None
            assert attempt.status is AttemptStatus.CANCELLING
            assert added == [EventType.JOB_CANCELLATION_REQUESTED]


def test_cancelling_before_launch_blocks_the_launch(database: Database, now: datetime) -> None:
    with database.write() as uow:
        job = bring_to(uow, now, JobStatus.SCHEDULED)
        lifecycle = JobLifecycle(uow, now=now)
        lifecycle.request_cancellation(job.id)
        with pytest.raises(StaleStateError):
            lifecycle.advance(job.id, expected=JobStatus.SCHEDULED, target=JobStatus.STARTING)


def test_reservation_follows_the_attempt(database: Database, now: datetime) -> None:
    expected = {
        JobStatus.SCHEDULED: ReservationStatus.PENDING,
        JobStatus.STARTING: ReservationStatus.PENDING,
        JobStatus.RUNNING: ReservationStatus.ACTIVE,
        JobStatus.PAUSING: ReservationStatus.ACTIVE,
        # A termination request must not free the GPU.
        JobStatus.CANCELLING: ReservationStatus.RELEASING,
    }
    for status in JobStatus:
        with database.write() as uow:
            job = bring_to(uow, now, status)
            held = [item for item in uow.reservations.list_held() if item.job_id == job.id]
            assert [item.status for item in held] == (
                [expected[status]] if status in expected else []
            )
            released = event_types(uow, job.id).count(EventType.RESOURCE_RELEASED)
            attempted = JobStatus.SCHEDULED in ROUTES[status]
            assert released == (1 if attempted and status not in expected else 0)


def test_activation_time_is_recorded_once(database: Database, now: datetime) -> None:
    later = now + timedelta(seconds=9)
    with database.write() as uow:
        job = bring_to(uow, now, JobStatus.STARTING)
        (pending,) = uow.reservations.list_held()
        assert pending.activated_at is None
        lifecycle = JobLifecycle(uow, now=later)
        lifecycle.advance(job.id, expected=JobStatus.STARTING, target=JobStatus.RUNNING)
        lifecycle.request_cancellation(job.id)
        (releasing,) = uow.reservations.list_held()
    assert releasing.activated_at == later


@pytest.mark.parametrize(
    ("resources", "memory", "exclusive"),
    [
        (ResourceRequest(vram_gb=2), 2048, False),
        (ResourceRequest(vram_gb=2, exclusive=True), 2048, True),
        # Nothing may share a GPU with a job of unknown size.
        (ResourceRequest(), None, True),
    ],
)
def test_reservation_reflects_the_request(
    database: Database,
    now: datetime,
    resources: ResourceRequest,
    memory: int | None,
    exclusive: bool,
) -> None:
    with database.write() as uow:
        add_gpu(uow, now)
        lifecycle = JobLifecycle(uow, now=now)
        job = lifecycle.submit(SPEC.model_copy(update={"resources": resources}))
        lifecycle.schedule(job.id, expected=JobStatus.QUEUED, gpu_uuids=[GPU])
        (held,) = uow.reservations.list_held()
    assert (held.reserved_memory_mb, held.exclusive) == (memory, exclusive)
