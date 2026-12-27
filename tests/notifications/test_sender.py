import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

from gpuqueue.config import NotifierConfig
from gpuqueue.core import JobLifecycle, JobManager
from gpuqueue.core.lifecycle import Outcome
from gpuqueue.database import Database
from gpuqueue.domain import EventType, JobSpec, JobStatus
from gpuqueue.metrics import RuntimeMetrics
from gpuqueue.notifications import Notification, NotificationSender, UndeliverableError

SPEC = JobSpec.model_validate({"command": ["x"], "name": "video", "resources": {"vram_gb": 1}})


class Recorder:
    def __init__(self) -> None:
        self.received: list[Notification] = []
        self.failure: Exception | None = None
        self.closed = 0
        self.arrived = threading.Event()

    def notify(self, notification: Notification) -> None:
        if self.failure is not None:
            raise self.failure
        self.received.append(notification)
        self.arrived.set()

    def close(self) -> None:
        self.closed += 1

    @property
    def events(self) -> list[tuple[str, str]]:
        return [(item.job_id, item.event) for item in self.received]


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def metrics() -> RuntimeMetrics:
    return RuntimeMetrics()


Create = Callable[..., NotificationSender]


@pytest.fixture
def create(database: Database, recorder: Recorder, metrics: RuntimeMetrics, clock: Any) -> Create:
    def build(**config: Any) -> NotificationSender:
        return NotificationSender(
            "team",
            recorder,
            NotifierConfig.model_validate({"type": "test", **config}),
            database=database,
            metrics=metrics,
            clock=clock.utc,
            monotonic=clock.monotonic,
            interval_seconds=0.01,
        )

    return build


def cancelled(job_manager: JobManager) -> tuple[str, str]:
    """Submit and cancel a job, and return the event of its end."""
    job = job_manager.submit(SPEC, submitted_by="alice")
    job_manager.cancel(job.id)
    return job.id, "job.cancelled"


def test_only_what_happens_from_now_on(
    create: Create, recorder: Recorder, job_manager: JobManager, database: Database
) -> None:
    cancelled(job_manager)
    sender = create()
    sender.send_pending()
    assert recorder.events == []
    expected = [cancelled(job_manager) for _ in range(3)]
    sender.send_pending()
    sender.send_pending()
    assert recorder.events == expected
    # A restarted daemon continues where this one stopped.
    expected.append(cancelled(job_manager))
    create().send_pending()
    assert recorder.events == expected


def test_what_was_not_sent_before_a_restart(
    create: Create, recorder: Recorder, job_manager: JobManager, clock: Any
) -> None:
    create().send_pending()
    recorder.failure = OSError("down")
    expected = [cancelled(job_manager), cancelled(job_manager)]
    create().send_pending()
    recorder.failure = None
    create().send_pending()
    assert recorder.events == expected


def test_choice_of_events(create: Create, recorder: Recorder, job_manager: JobManager) -> None:
    sender = create(events=["job.submitted", "job.paused"])
    sender.send_pending()
    job = job_manager.submit(SPEC)
    job_manager.pause(job.id)
    job_manager.resume(job.id)
    sender.send_pending()
    assert recorder.events == [(job.id, "job.submitted"), (job.id, "job.paused")]


def test_more_than_one_batch(
    create: Create, recorder: Recorder, job_manager: JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("gpuqueue.notifications.sender._BATCH", 2)
    sender = create()
    sender.send_pending()
    expected = [cancelled(job_manager) for _ in range(5)]
    sender.send_pending()
    assert recorder.events == expected


def test_failures_are_repeated_in_order_and_ever_less_often(
    create: Create,
    recorder: Recorder,
    job_manager: JobManager,
    clock: Any,
    metrics: RuntimeMetrics,
) -> None:
    sender = create()
    sender.send_pending()
    recorder.failure = OSError("down")
    expected = [cancelled(job_manager), cancelled(job_manager)]

    def failures() -> int:
        return metrics.snapshot().notifications.get(("team", "failed"), 0)

    waits = []
    for number in range(1, 11):
        waited = 0
        while failures() < number:
            clock.advance(1)
            waited += 1
            sender.send_pending()
        waits.append(waited)
    assert waits == [1, 2, 4, 8, 16, 32, 64, 128, 256, 300]
    assert recorder.events == []
    recorder.failure = None
    clock.advance(300)
    sender.send_pending()
    assert recorder.events == expected
    assert metrics.snapshot().notifications["team", "delivered"] == 2


def test_giving_up(
    create: Create,
    recorder: Recorder,
    job_manager: JobManager,
    clock: Any,
    metrics: RuntimeMetrics,
) -> None:
    sender = create(max_age_hours=1)
    sender.send_pending()
    cancelled(job_manager)
    recorder.failure = OSError("down")
    sender.send_pending()
    clock.advance(3601)
    recorder.failure = None
    fresh = cancelled(job_manager)
    sender.send_pending()
    assert recorder.events == [fresh]

    recorder.failure = UndeliverableError("the receiver does not want it")
    cancelled(job_manager)
    sender.send_pending()
    recorder.failure = None
    last = cancelled(job_manager)
    sender.send_pending()
    assert recorder.events == [fresh, last]
    assert metrics.snapshot().notifications["team", "dropped"] == 2


def test_content(
    create: Create,
    recorder: Recorder,
    job_manager: JobManager,
    database: Database,
    now: datetime,
) -> None:
    sender = create()
    sender.send_pending()
    spec = SPEC.model_copy(
        update={"group": "g", "execution": SPEC.execution.model_copy(update={"retries": 1})}
    )
    job = job_manager.submit(spec, submitted_by="alice")
    with database.write() as uow:
        uow.gpus.upsert(uuid="GPU-a", current_index=0, name="T", total_memory_mb=9999, now=now)
        lifecycle = JobLifecycle(uow, now=now)
        lifecycle.schedule(job.id, expected=JobStatus.QUEUED, gpu_uuids=["GPU-a"])
        lifecycle.advance(job.id, expected=JobStatus.SCHEDULED, target=JobStatus.STARTING)
        lifecycle.conclude(
            job.id,
            target=JobStatus.FAILED,
            outcome=Outcome(exit_code=3, termination_reason="exited", error_message="Exit code 3."),
            retry_delay=lambda _: 60,
        )
    sender.send_pending()
    (item,) = recorder.received
    assert (item.event, item.created_at) == ("job.failed", now)
    assert (item.job_id, item.job_name, item.group) == (job.id, "video", "g")
    assert (item.submitted_by, item.attempt_number) == ("alice", 1)
    assert item.job_status == "RETRY_WAIT"
    assert item.error_message == "Exit code 3."
    assert item.details["exit_code"] == 3
    assert item.summary == (
        f"GPUQueue job 'video' ({job.id}): failed, will be tried again. Exit code 3."
    )


def test_running_as_a_service(create: Create, recorder: Recorder, job_manager: JobManager) -> None:
    sender = create()
    sender.start()
    # Everything after start() counts, even if the thread has not run yet.
    expected = cancelled(job_manager)
    assert recorder.arrived.wait(10)
    assert recorder.events == [expected]
    sender.stop()
    sender.stop()
    assert recorder.closed == 1


def test_a_lost_position_starts_again_from_now(
    create: Create, recorder: Recorder, job_manager: JobManager, database: Database, now: datetime
) -> None:
    """For example because an older copy of the database was put back."""
    create().send_pending()
    cancelled(job_manager)
    with database.write() as uow:
        uow.settings.set("notifications.team.last_event", "unknown", now=now)
    sender = create()
    sender.send_pending()
    assert recorder.events == []
    expected = cancelled(job_manager)
    sender.send_pending()
    assert recorder.events == [expected]


def test_the_default_is_how_jobs_end() -> None:
    assert {event.value for event in NotifierConfig(type="x").events} == {
        "job.completed",
        "job.failed",
        "job.timed_out",
        "job.interrupted",
        "job.cancelled",
    }
    assert EventType.JOB_PAUSED not in NotifierConfig(type="x").events


def test_nothing_is_missed_while_the_thread_starts(
    create: Create, recorder: Recorder, job_manager: JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender = create()
    with monkeypatch.context() as patch:
        patch.setattr(sender._thread, "start", lambda: None)  # A thread that is very slow.
        sender.start()
    expected = cancelled(job_manager)
    sender.send_pending()
    assert recorder.events == [expected]
