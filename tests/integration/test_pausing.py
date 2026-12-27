"""Pausing, from the state machine to a real program."""

import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

from gpuqueue.constants import PAUSED_EXIT_CODE
from gpuqueue.core import JobLifecycle, Outcome
from gpuqueue.database import Database, UnitOfWork
from gpuqueue.domain import EventType, Job, JobSpec, JobStatus
from gpuqueue.exceptions import ConflictError
from gpuqueue.integrations import job as helpers
from gpuqueue.sdk import GPUQueue
from gpuqueue.sdk import JobStatus as Status
from tests.integration.support import KEY

EXAMPLE = Path(__file__).parents[2] / "examples" / "pausing" / "count.py"
PAUSED = Outcome(exit_code=PAUSED_EXIT_CODE, termination_reason="exited")


def running(uow: UnitOfWork, now: datetime, *, pausable: bool = True, retries: int = 0) -> Job:
    uow.gpus.upsert(uuid="GPU-a", current_index=0, name="T", total_memory_mb=24576, now=now)
    spec = {
        "command": ["x"],
        "resources": {"vram_gb": 1},
        "execution": {"pausable": pausable, "retries": retries},
    }
    job = JobLifecycle(uow, now=now).submit(JobSpec.model_validate(spec))
    return start(uow, now, job)


def start(uow: UnitOfWork, now: datetime, job: Job) -> Job:
    lifecycle = JobLifecycle(uow, now=now)
    job, _ = lifecycle.schedule(job.id, expected=job.status, gpu_uuids=["GPU-a"])
    for target in (JobStatus.STARTING, JobStatus.RUNNING):
        job = lifecycle.advance(job.id, expected=job.status, target=target)
    return job


def end(uow: UnitOfWork, now: datetime, job: Job, target: JobStatus, outcome: Outcome) -> Job:
    return JobLifecycle(uow, now=now).conclude(
        job.id, target=target, outcome=outcome, retry_delay=lambda _: 0
    )


def test_pause_and_resume(database: Database, now: datetime) -> None:
    with database.write() as uow:
        job = running(uow, now)
        uow.jobs.set_progress(job.id, percent=40, message="x", now=now)
        lifecycle = JobLifecycle(uow, now=now)
        assert lifecycle.pause(job.id).status is JobStatus.PAUSING
        assert lifecycle.pause(job.id).status is JobStatus.PAUSING
        assert len(uow.reservations.list_held()) == 1  # It is still running.

        paused = end(uow, now, job, JobStatus.FAILED, PAUSED)
        assert (paused.status, paused.error_message) == (JobStatus.PAUSED, None)
        assert uow.reservations.list_held() == []
        assert uow.jobs.list_due_retries(now) == []

        resumed = lifecycle.resume(job.id)
        assert (resumed.status, resumed.progress_percent) == (JobStatus.QUEUED, 40)
        again = start(uow, now, resumed)
        attempt = uow.attempts.latest_for_job(again.id)
        assert attempt
        assert attempt.attempt_number == 2


@pytest.mark.parametrize(
    ("target", "outcome", "expected"),
    [
        # It finished before it noticed, or failed while saving.
        (JobStatus.COMPLETED, Outcome(exit_code=0, termination_reason="exited"), "COMPLETED"),
        (JobStatus.FAILED, Outcome(exit_code=1, termination_reason="exited"), "FAILED"),
        (JobStatus.TIMED_OUT, Outcome(exit_code=75, termination_reason="timeout"), "TIMED_OUT"),
        (JobStatus.INTERRUPTED, Outcome(termination_reason="daemon_lost"), "INTERRUPTED"),
    ],
)
def test_other_endings(
    database: Database, now: datetime, target: JobStatus, outcome: Outcome, expected: str
) -> None:
    with database.write() as uow:
        job = running(uow, now)
        JobLifecycle(uow, now=now).pause(job.id)
        assert end(uow, now, job, target, outcome).status == expected


def test_the_exit_code_means_nothing_unasked(database: Database, now: datetime) -> None:
    with database.write() as uow:
        assert end(uow, now, running(uow, now), JobStatus.FAILED, PAUSED).status == "FAILED"


def test_pauses_do_not_use_up_retries(database: Database, now: datetime) -> None:
    with database.write() as uow:
        job = running(uow, now, retries=1)
        lifecycle = JobLifecycle(uow, now=now)
        for _ in range(2):
            lifecycle.pause(job.id)
            end(uow, now, job, JobStatus.FAILED, PAUSED)
            job = start(uow, now, lifecycle.resume(job.id))
        failed = Outcome(exit_code=1, termination_reason="exited")
        job = end(uow, now, job, JobStatus.FAILED, failed)
        assert job.status is JobStatus.QUEUED
        assert end(uow, now, start(uow, now, job), JobStatus.FAILED, failed).status == "FAILED"


def test_a_request_can_be_withdrawn(database: Database, now: datetime) -> None:
    with database.write() as uow:
        job = running(uow, now)
        lifecycle = JobLifecycle(uow, now=now)
        lifecycle.pause(job.id)
        carried_on = lifecycle.resume(job.id)
        assert (carried_on.status, carried_on.started_at) == (JobStatus.RUNNING, job.started_at)
        types = [event.event_type for event in uow.events.list_for_job(job.id).items]
        assert types[-2:] == [EventType.JOB_PAUSE_REQUESTED, EventType.JOB_PAUSE_WITHDRAWN]

        # The program may have seen the request before that. Its work is saved, so go on.
        queued = end(uow, now, job, JobStatus.FAILED, PAUSED)
        assert (queued.status, uow.reservations.list_held()) == (JobStatus.QUEUED, [])
        # In the next attempt, nobody asked.
        again = start(uow, now, queued)
        assert end(uow, now, again, JobStatus.FAILED, PAUSED).status == "FAILED"


def test_who_can_be_paused(database: Database, now: datetime) -> None:
    with database.write() as uow:
        lifecycle = JobLifecycle(uow, now=now)
        job = running(uow, now, pausable=False)
        with pytest.raises(ConflictError, match="not submitted as pausable"):
            lifecycle.pause(job.id)
        with pytest.raises(ConflictError, match="cannot be resumed"):
            lifecycle.resume(job.id)
        end(uow, now, job, JobStatus.COMPLETED, Outcome(exit_code=0))
        with pytest.raises(ConflictError, match="cannot be paused"):
            lifecycle.pause(job.id)
        # Without a process, no cooperation is needed.
        waiting = lifecycle.submit(JobSpec(command=("x",)))
        assert lifecycle.pause(waiting.id).status is JobStatus.PAUSED
        assert lifecycle.request_cancellation(waiting.id).status is JobStatus.CANCELLED


def test_a_real_program_continues_where_it_was(endpoint: str, tmp_path: Path) -> None:
    assert helpers.PAUSED_EXIT_CODE == PAUSED_EXIT_CODE
    with GPUQueue(endpoint, api_key=KEY) as queue:
        job_id = queue.submit(
            [sys.executable, EXAMPLE, "60", "state"],
            working_dir=tmp_path,
            vram_gb=20,
            pausable=True,
        ).id
        for _ in range(200):
            if (queue.get_job(job_id).progress_percent or 0) > 0:
                break
            time.sleep(0.05)
        assert queue.pause(job_id).status == "PAUSING"
        for _ in range(200):
            if queue.get_job(job_id).status == "PAUSED":
                break
            time.sleep(0.05)
        job = queue.get_job(job_id)
        assert (job.status, job.error_message) == (Status.PAUSED, None)
        saved = int((tmp_path / "state").read_text())
        assert 0 < saved < 60

        # Its GPU is free for others, and it does not start again by itself.
        other = queue.submit(["true"], working_dir=tmp_path, vram_gb=20)
        ended = queue.wait(other.id, timeout=20, poll_interval=0.05)
        assert (ended.status, ended.error_message) == ("COMPLETED", None)
        assert [item.id for item in queue.queue().paused] == [job_id]

        queue.resume(job_id)
        assert queue.wait(job_id, timeout=30, poll_interval=0.05).status == "COMPLETED"
        output = queue.get_logs(job_id).text
        assert output == f"Starting after step {saved}\nFinished all 60 steps\n"
