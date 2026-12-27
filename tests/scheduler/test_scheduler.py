"""The scheduler against a real database, fake GPUs, and a manual clock."""

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest

from gpuqueue.config import ExecutionConfig, GPUConfig, SchedulerConfig
from gpuqueue.core import JobLifecycle, JobManager, ResourceManager, Scheduler
from gpuqueue.database import Database
from gpuqueue.domain import EventType, Job, JobAttempt, JobSpec, JobStatus, ReservationStatus
from gpuqueue.exceptions import DatabaseError, DispatchError
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.telemetry import TelemetryCollector


class RecordingDispatcher:
    def __init__(self) -> None:
        self.jobs: list[str] = []
        self.hook: Callable[[Job, JobAttempt], None] = lambda job, attempt: None

    def dispatch(self, job: Job, attempt: JobAttempt) -> None:
        self.hook(job, attempt)
        self.jobs.append(job.id)


class World:
    """Everything a scheduling scenario needs."""

    def __init__(
        self,
        database: Database,
        telemetry: TelemetryCollector,
        provider: FakeHardwareProvider,
        manager: JobManager,
        clock: Any,
    ) -> None:
        self.database = database
        self.telemetry = telemetry
        self.provider = provider
        self.manager = manager
        self.clock = clock
        self.dispatcher = RecordingDispatcher()
        self.scheduler = self.new_scheduler()

    def new_scheduler(self, config: SchedulerConfig | None = None) -> Scheduler:
        return Scheduler(
            self.database,
            telemetry=self.telemetry.state,
            resources=ResourceManager(GPUConfig()),
            dispatcher=self.dispatcher,
            config=config or SchedulerConfig(),
            retry_delay=ExecutionConfig().retry_delay,
            clock=self.clock.utc,
        )

    def submit(self, gb: float = 1, *, priority: str = "normal", **resources: Any) -> str:
        spec = JobSpec.model_validate(
            {"command": ["x"], "priority": priority, "resources": {"vram_gb": gb, **resources}}
        )
        job_id = self.manager.submit(spec).id
        self.clock.advance(0.001)  # Distinct creation times.
        return job_id

    def tick(self) -> list[str]:
        self.telemetry.collect_once()
        return self.scheduler.schedule_once()

    def status(self, job_id: str) -> JobStatus:
        return self.manager.get(job_id).job.status

    def gpu_of(self, job_id: str) -> str | None:
        attempt = self.manager.get(job_id).latest_attempt
        return attempt.gpu_uuid if attempt else None

    def advance(self, job_id: str, *targets: JobStatus) -> None:
        for target in targets:
            with self.database.write() as uow:
                JobLifecycle(uow, now=self.clock.utc()).advance(
                    job_id, expected=uow.jobs.get(job_id).status, target=target
                )

    def events(self, job_id: str) -> list[EventType]:
        with self.database.read() as uow:
            return [event.event_type for event in uow.events.list_for_job(job_id).items]

    def last_payload(self, job_id: str) -> dict[str, Any]:
        with self.database.read() as uow:
            return uow.events.list_for_job(job_id).items[-1].payload

    def held(self) -> list[tuple[str, ReservationStatus]]:
        with self.database.read() as uow:
            return [(item.job_id, item.status) for item in uow.reservations.list_held()]


@pytest.fixture
def world(
    database: Database,
    telemetry: TelemetryCollector,
    provider: FakeHardwareProvider,
    job_manager: JobManager,
    clock: Any,
) -> World:
    return World(database, telemetry, provider, job_manager, clock)


def test_eligible_job_is_reserved_then_dispatched(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    job_id = world.submit(12)
    seen: list[Any] = []
    # The reservation must be durable before anything could be launched.
    world.dispatcher.hook = lambda job, attempt: seen.append(
        (job.status, attempt.gpu_uuid, world.held())
    )

    assert world.tick() == [job_id]
    assert seen == [(JobStatus.SCHEDULED, "GPU-a", [(job_id, ReservationStatus.PENDING)])]
    assert world.events(job_id)[-2:] == [EventType.JOB_SCHEDULED, EventType.RESOURCE_RESERVED]
    assert world.tick() == []


def test_no_gpu_available(world: World) -> None:
    job_id = world.submit()
    assert world.tick() == []
    assert world.status(job_id) is JobStatus.WAITING
    assert world.last_payload(job_id)["reason"] == "NO_ELIGIBLE_GPU"
    assert world.held() == []


def test_waiting_is_explained_once_per_cause(world: World) -> None:
    world.provider.add_gpu("GPU-a", used_memory_mb=20000)
    job_id = world.submit(12)
    world.tick()
    assert world.last_payload(job_id)["gpus"][0]["code"] == "INSUFFICIENT_MEMORY"
    count = len(world.events(job_id))

    world.provider.set_used_memory("GPU-a", 19000)
    world.tick()
    assert len(world.events(job_id)) == count

    with world.database.write() as uow:
        uow.gpus.set_enabled("GPU-a", enabled=False)
    world.tick()
    assert world.events(job_id)[-1] is EventType.SCHEDULER_NO_ELIGIBLE_GPU
    assert world.last_payload(job_id)["gpus"][0]["code"] == "DISABLED"
    assert len(world.events(job_id)) == count + 1


def test_waiting_job_runs_once_capacity_is_confirmed_free(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    first, second = world.submit(12), world.submit(12)
    assert world.tick() == [first]
    assert world.status(second) is JobStatus.WAITING

    world.advance(first, JobStatus.STARTING, JobStatus.RUNNING)
    world.provider.set_used_memory("GPU-a", 12288)
    world.clock.advance(2)
    assert world.tick() == []
    world.advance(first, JobStatus.CANCELLING)
    world.provider.set_used_memory("GPU-a", 0)
    # Memory looks free, but termination is not confirmed.
    assert world.tick() == []
    world.advance(first, JobStatus.CANCELLED)
    assert world.tick() == [second]


def test_running_process_is_not_counted_twice(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    first = world.submit(10)
    world.tick()
    world.advance(first, JobStatus.STARTING, JobStatus.RUNNING)
    world.provider.set_used_memory("GPU-a", 10240)
    world.clock.advance(2)
    second = world.submit(12)  # 24 - 10 - 1.5 = 12.5
    assert world.tick() == [second]


def test_one_pass_accounts_for_its_own_reservations(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    jobs = [world.submit(7) for _ in range(5)]
    assert world.tick() == jobs[:3]


def test_multiple_gpus_are_spread_over_and_can_be_requested(world: World) -> None:
    for uuid in ("GPU-a", "GPU-b", "GPU-c"):
        world.provider.add_gpu(uuid)
    pinned = world.submit(gpu=1, priority="high")
    others = [world.submit(), world.submit()]
    assert world.tick() == [pinned, *others]
    assert world.gpu_of(pinned) == "GPU-b"
    assert {world.gpu_of(job_id) for job_id in others} == {"GPU-a", "GPU-c"}


def test_exclusive_job_waits_for_an_empty_gpu_and_then_keeps_others_off(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    shared = world.submit()
    world.tick()
    exclusive = world.submit(exclusive=True, priority="high")
    assert world.tick() == []
    world.advance(shared, JobStatus.CANCELLING, JobStatus.CANCELLED)
    later = world.submit()
    assert world.tick() == [exclusive]
    assert world.status(later) is JobStatus.WAITING


def test_priority_then_fifo(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    low, first, second, critical = (
        world.submit(priority="low"),
        world.submit(),
        world.submit(),
        world.submit(priority="critical"),
    )
    assert world.tick() == [critical, first, second, low]


def test_aging_prevents_starvation(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    old = world.submit(20, priority="low")
    fresh = [world.submit(20, priority="critical")]
    assert world.tick() == fresh
    world.advance(fresh[0], JobStatus.CANCELLING, JobStatus.CANCELLED)
    world.clock.advance(900)
    world.submit(20, priority="critical")
    assert world.tick() == [old]


def test_large_job_does_not_block_smaller_ones_and_is_told(world: World) -> None:
    world.provider.add_gpu("GPU-a", used_memory_mb=12000)
    large = world.submit(20, priority="high")
    small = [world.submit(), world.submit()]
    assert world.tick() == small
    assert world.status(large) is JobStatus.WAITING
    assert world.events(large)[-2:] == [EventType.JOB_WAITING, EventType.SCHEDULER_JOB_BYPASSED]
    assert world.last_payload(large) == {"bypassed_by": small[0]}

    # Repeated bypasses for the same cause are not repeated in the log.
    count = len(world.events(large))
    world.submit()
    assert len(world.tick()) == 1
    assert len(world.events(large)) == count


def test_a_later_bypass_of_a_waiting_job_is_reported(world: World) -> None:
    world.provider.add_gpu("GPU-a", used_memory_mb=12000)
    large = world.submit(20)
    world.tick()
    small = world.submit()
    world.tick()
    assert world.events(large)[-1] is EventType.SCHEDULER_JOB_BYPASSED
    assert world.last_payload(large) == {"bypassed_by": small}


def test_stale_telemetry_blocks_then_recovers(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    world.telemetry.collect_once()
    job_id = world.submit()
    world.clock.advance(6)
    assert world.scheduler.schedule_once() == []
    assert world.last_payload(job_id)["reason"] == "TELEMETRY_STALE"
    assert world.tick() == [job_id]


def test_gpu_disabled_between_deciding_and_reserving(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.provider.add_gpu("GPU-a")
    world.telemetry.collect_once()
    job_id = world.submit()
    real_write = world.database.write

    def disable_first() -> Any:
        monkeypatch.setattr(world.database, "write", real_write)
        with real_write() as uow:
            uow.gpus.set_enabled("GPU-a", enabled=False)
        return real_write()

    monkeypatch.setattr(world.database, "write", disable_first)
    assert world.scheduler.schedule_once() == []
    assert world.status(job_id) is JobStatus.WAITING
    assert world.held() == []


def test_job_cancelled_between_reading_and_reserving(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.provider.add_gpu("GPU-a")
    world.telemetry.collect_once()
    job_id = world.submit()
    real_write = world.database.write

    def cancel_first() -> Any:
        monkeypatch.setattr(world.database, "write", real_write)
        world.manager.cancel(job_id)
        return real_write()

    monkeypatch.setattr(world.database, "write", cancel_first)
    assert world.scheduler.schedule_once() == []
    assert world.status(job_id) is JobStatus.CANCELLED
    assert world.dispatcher.jobs == []
    assert world.held() == []


def test_failed_dispatch_fails_the_job_and_frees_the_gpu(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    bad, good = world.submit(20, priority="high"), world.submit(20)

    def refuse(job: Job, _attempt: JobAttempt) -> None:
        if job.id == bad:
            raise DispatchError("executable not found")

    world.dispatcher.hook = refuse
    assert world.tick() == [good]
    detail = world.manager.get(bad)
    assert detail.job.status is JobStatus.FAILED
    assert detail.job.error_message == "executable not found"
    assert detail.latest_attempt is not None
    assert detail.latest_attempt.termination_reason == "dispatch_failed"
    assert [job_id for job_id, _ in world.held()] == [good]


def test_failed_dispatch_of_a_job_being_cancelled(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    job_id = world.submit()

    def cancel_and_refuse(job: Job, _attempt: JobAttempt) -> None:
        world.manager.cancel(job.id)
        raise DispatchError("cancelled before launch")

    world.dispatcher.hook = cancel_and_refuse
    world.tick()
    assert world.status(job_id) is JobStatus.CANCELLED
    assert world.held() == []


def test_uncertain_dispatch_keeps_the_reservation(world: World) -> None:
    """A process might exist, so the memory must not be promised to anyone else."""
    world.provider.add_gpu("GPU-a")
    first, second = world.submit(20, priority="high"), world.submit(20)

    def explode(_job: Job, _attempt: JobAttempt) -> None:
        raise RuntimeError("bug")

    world.dispatcher.hook = explode
    assert world.tick() == []
    assert world.status(first) is JobStatus.SCHEDULED
    assert world.held() == [(first, ReservationStatus.PENDING)]
    assert world.status(second) is JobStatus.WAITING


def test_one_faulty_job_does_not_stop_the_queue(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.provider.add_gpu("GPU-a")
    faulty, healthy = world.submit(priority="high"), world.submit()
    real = JobLifecycle.schedule

    def schedule(self: JobLifecycle, job_id: str, **options: Any) -> Any:
        if job_id == faulty:
            raise DatabaseError("corrupt")
        return real(self, job_id, **options)

    monkeypatch.setattr(JobLifecycle, "schedule", schedule)
    assert world.tick() == [healthy]
    assert world.status(faulty) is JobStatus.QUEUED


def test_competing_schedulers_never_overbook(world: World) -> None:
    """Only one daemon should run, but the database must hold even if two do."""
    world.provider.add_gpu("GPU-a")
    world.telemetry.collect_once()
    for _ in range(12):
        world.submit(5)
    barrier = threading.Barrier(4)

    def run() -> list[str]:
        scheduler = world.new_scheduler()
        barrier.wait()
        return scheduler.schedule_once()

    with ThreadPoolExecutor(4) as pool:
        results = [future.result() for future in [pool.submit(run) for _ in range(4)]]
    scheduled = [job_id for result in results for job_id in result]
    # (24576 - 1536) // 5120 = 4
    assert len(scheduled) == len(set(scheduled)) == len(world.held()) == 4


def test_submissions_during_scheduling_are_all_scheduled_once(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    world.telemetry.collect_once()
    spec = JobSpec.model_validate({"command": ["x"], "resources": {"vram_gb": 0.1}})

    with ThreadPoolExecutor(4) as pool:
        submissions = [pool.submit(world.manager.submit, spec) for _ in range(40)]
        while not all(future.done() for future in submissions):
            world.scheduler.schedule_once()
        world.scheduler.schedule_once()
    assert sorted(world.dispatcher.jobs) == sorted(f.result().id for f in submissions)


def test_thread_keeps_scheduling_after_an_error(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.provider.add_gpu("GPU-a")
    world.telemetry.collect_once()
    world.submit()
    dispatched = threading.Event()
    world.dispatcher.hook = lambda job, attempt: dispatched.set()
    real_read = world.database.read
    failures = iter([True])

    def flaky_read() -> Any:
        if next(failures, False):
            raise DatabaseError("temporarily broken")
        return real_read()

    monkeypatch.setattr(world.database, "read", flaky_read)
    scheduler = world.new_scheduler(SchedulerConfig(interval_ms=1))
    scheduler.start()
    try:
        assert dispatched.wait(5)
    finally:
        scheduler.stop()


def test_automatic_retries_wait_longer_each_time(world: World) -> None:
    world.provider.add_gpu("GPU-a")
    spec = {"command": ["x"], "resources": {"vram_gb": 1}, "execution": {"retries": 2}}
    job_id = world.manager.submit(JobSpec.model_validate(spec)).id

    def refuse(_job: Job, _attempt: JobAttempt) -> None:
        raise DispatchError("no")

    world.dispatcher.hook = refuse
    for delay in (10, 20):
        world.tick()
        job = world.manager.get(job_id).job
        assert job.status is JobStatus.RETRY_WAIT
        assert job.retry_at == world.clock.utc() + timedelta(seconds=delay)
        assert world.last_payload(job_id)["delay_seconds"] == delay
        # A restarted daemon must neither forget the job nor start it early.
        world.scheduler = world.new_scheduler()
        world.clock.advance(delay - 1)
        world.tick()
        assert world.status(job_id) is JobStatus.RETRY_WAIT
        world.clock.advance(1)
    world.tick()
    job = world.manager.get(job_id).job
    assert (job.status, job.retry_at) == (JobStatus.FAILED, None)
    assert world.held() == []


def test_waiting_retry_can_be_hurried_or_cancelled(world: World) -> None:
    jobs = [world.submit(), world.submit()]
    for job_id in jobs:
        with world.database.write() as uow:
            lifecycle = JobLifecycle(uow, now=world.clock.utc())
            uow.gpus.upsert(
                uuid="GPU-a", current_index=0, name="x", total_memory_mb=9, now=world.clock.utc()
            )
            lifecycle.schedule(job_id, expected=JobStatus.QUEUED, gpu_uuid="GPU-a")
            for expected, target in (
                (JobStatus.SCHEDULED, JobStatus.FAILED),
                (JobStatus.FAILED, JobStatus.RETRY_WAIT),
            ):
                lifecycle.advance(job_id, expected=expected, target=target)
    assert world.manager.retry(jobs[0]).status is JobStatus.QUEUED
    assert world.manager.cancel(jobs[1]).status is JobStatus.CANCELLED
