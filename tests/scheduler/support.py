"""A scheduler with a real database, fake GPUs, and a manual clock."""

from collections.abc import Callable
from typing import Any

from gpuqueue.config import ExecutionConfig, GPUConfig, SchedulerConfig
from gpuqueue.core import JobLifecycle, JobManager, ResourceManager, Scheduler
from gpuqueue.database import Database
from gpuqueue.domain import EventType, Job, JobAttempt, JobSpec, JobStatus, ReservationStatus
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

    def submit(
        self,
        gb: float = 1,
        *,
        priority: str = "normal",
        group: str | None = None,
        **resources: Any,
    ) -> str:
        spec = JobSpec.model_validate(
            {
                "command": ["x"],
                "priority": priority,
                "group": group,
                "resources": {"vram_gb": gb, **resources},
            }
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

    def gpus_of(self, job_id: str) -> tuple[str, ...]:
        attempt = self.manager.get(job_id).latest_attempt
        return attempt.gpu_uuids if attempt else ()

    def finish(self, job_id: str) -> None:
        self.advance(job_id, JobStatus.STARTING, JobStatus.RUNNING, JobStatus.COMPLETED)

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
