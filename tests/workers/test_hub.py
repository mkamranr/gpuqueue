"""The daemon's side, driven message by message."""

import threading
from collections.abc import Callable
from typing import Any

import pytest

from gpuqueue.api.dependencies import Components
from gpuqueue.config import GPUConfig, SchedulerConfig
from gpuqueue.core import JobManager, ProgressTokens, ResourceManager, Scheduler
from gpuqueue.domain import Job, JobAttempt, JobSpec, JobStatus, LogStream
from gpuqueue.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidJobError,
    InvalidWorkerError,
    NotFoundError,
    WorkerElsewhereError,
    WorkerIncompatibleError,
    WorkerReplacedError,
)
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.telemetry import Freshness, TelemetryCollector
from gpuqueue.workers import WorkerHub, WorkerManager
from gpuqueue.workers.protocol import SyncRequest, SyncResponse

CAPABILITIES = {"version": "1", "hostname": "h", "platform": "p", "python_version": "3"}


class Caller:
    """A worker that says whatever a test wants."""

    def __init__(self, hub: WorkerHub, name: str = "box", gpus: tuple[str, ...] = ("GPU-r",)):
        self.hub = hub
        self.name = name
        self.gpus = gpus
        self.session = f"{name}-1"
        self.machine = f"machine-of-{name}"
        self.sequence = 0

    def sync(self, **values: Any) -> SyncResponse:
        self.sequence += 1
        message = {
            "protocol": 1,
            "session": self.session,
            "sequence": self.sequence,
            "machine_id": self.machine,
            "capabilities": CAPABILITIES,
            "telemetry": {
                "sampled_ago": 0,
                "gpus": [
                    {
                        "uuid": uuid,
                        "index": index,
                        "name": "Remote GPU",
                        "total_memory_mb": 24576,
                        "used_memory_mb": 0,
                        "free_memory_mb": 24576,
                    }
                    for index, uuid in enumerate(self.gpus)
                ],
            },
            **values,
        }
        return self.hub.sync(self.name, SyncRequest.model_validate(message))


class Setup:
    def __init__(self, components: Components, scheduler: Scheduler, clock: Any) -> None:
        self.hub = components.hub
        self.workers = components.workers
        self.database = components.database
        self.jobs = components.jobs
        self.scheduler = scheduler
        self.clock = clock

    def caller(self, name: str = "box", **options: Any) -> Caller:
        self.workers.add(name)
        caller = Caller(self.hub, name, **options)
        caller.sync()
        return caller

    def submit(self, **resources: Any) -> str:
        values = {"vram_gb": 20, "worker": "box", **resources}
        execution = values.pop("execution", {})
        return self.jobs.submit(
            JobSpec.model_validate(
                {"command": ["true"], "resources": values, "execution": execution}
            )
        ).id

    def assign(self, **resources: Any) -> tuple[str, str]:
        """Return the IDs of a job that was just assigned, and of its attempt."""
        job_id = self.submit(**resources)
        assert self.scheduler.schedule_once() == [job_id]
        return job_id, self.attempt(job_id).id

    def start(self, caller: Caller, **resources: Any) -> tuple[str, str]:
        job_id, attempt_id = self.assign(**resources)
        assert [item.attempt_id for item in caller.sync().offers] == [attempt_id]
        assert caller.sync(accepted=[attempt_id]).start == (attempt_id,)
        return job_id, attempt_id

    def job(self, job_id: str) -> Job:
        with self.database.read() as uow:
            return uow.jobs.get(job_id)

    def attempt(self, job_id: str) -> JobAttempt:
        with self.database.read() as uow:
            attempt = uow.attempts.latest_for_job(job_id)
        assert attempt is not None
        return attempt

    def held(self) -> int:
        with self.database.read() as uow:
            return len(uow.reservations.list_held())


@pytest.fixture
def make_hub(
    components: Components, progress_tokens: ProgressTokens, clock: Any
) -> Callable[[], WorkerHub]:
    """Create what a restarted daemon would have."""
    return lambda: WorkerHub(
        components.database,
        settings=components.settings,
        logs=components.logs,
        progress_tokens=progress_tokens,
        local_telemetry=components.telemetry.state,
        clock=clock.utc,
        monotonic=clock.monotonic,
    )


@pytest.fixture
def setup(components: Components, job_manager: JobManager, clock: Any) -> Setup:
    components.telemetry.collect_once()
    job_manager._on_cancelling = components.hub.request_cancellation
    scheduler = Scheduler(
        components.database,
        telemetry=components.hub.fleet,
        resources=ResourceManager(GPUConfig()),
        dispatcher=components.hub,
        config=SchedulerConfig(),
        retry_delay=lambda _: 0,
        clock=clock.utc,
    )
    return Setup(components, scheduler, clock)


def ended(attempt_id: str, status: str = "COMPLETED", **values: Any) -> dict[str, Any]:
    end = {"status": status, "ago": 0, "exit_code": 0, "termination_reason": "exited", **values}
    return {"attempt_id": attempt_id, "pid": 7, "started_ago": 0, "ended": end}


def test_steps_of_a_job(setup: Setup) -> None:
    caller = setup.caller()
    job_id, attempt_id = setup.assign()
    offer = caller.sync().offers[0]
    assert (offer.job_id, offer.gpu_uuids) == (job_id, ("GPU-r",))
    assert offer.spec["command"] == ["true"]
    # Offering changes nothing: the worker may never have heard of it.
    assert setup.job(job_id).status is JobStatus.SCHEDULED
    assert caller.sync(accepted=[attempt_id]).start == (attempt_id,)
    assert setup.job(job_id).status is JobStatus.STARTING
    running = {"attempt_id": attempt_id, "pid": 7, "started_ago": 2}
    assert caller.sync(attempts=[running]) == SyncResponse()
    assert setup.job(job_id).status is JobStatus.RUNNING
    setup.clock.advance(10)
    running["peak_memory_mb"] = {"GPU-r": 500, "GPU-other": 9}
    caller.sync(attempts=[running])
    assert setup.jobs.get(job_id).peak_memory_mb == 500
    response = caller.sync(attempts=[ended(attempt_id, ago=4)])
    assert response == SyncResponse(forget=(attempt_id,))
    job, attempt = setup.job(job_id), setup.attempt(job_id)
    assert (job.status, attempt.worker, attempt.pid) == (JobStatus.COMPLETED, "box", 7)
    assert job.finished_at is not None
    assert (setup.clock.utc() - job.finished_at).total_seconds() == 4
    assert setup.held() == 0


def test_every_answer_can_be_lost(setup: Setup) -> None:
    """The worker then says the same again, and must get the same answer."""
    caller = setup.caller()
    job_id, attempt_id = setup.assign()
    assert caller.sync().offers == caller.sync().offers != ()
    for _ in range(2):
        assert caller.sync(accepted=[attempt_id]).start == (attempt_id,)
    for _ in range(2):
        assert caller.sync(attempts=[ended(attempt_id)]).forget == (attempt_id,)
    assert setup.job(job_id).status is JobStatus.COMPLETED


def test_an_offer_is_withdrawn_from_a_silent_worker(setup: Setup) -> None:
    caller = setup.caller()
    job_id, attempt_id = setup.assign()
    caller.sync()
    setup.clock.advance(14)
    setup.hub.check_once()
    assert setup.job(job_id).status is JobStatus.SCHEDULED
    setup.clock.advance(2)
    setup.hub.check_once()
    assert setup.job(job_id).status is JobStatus.QUEUED
    assert setup.held() == 0
    # It had accepted just before. It must not start it now.
    response = caller.sync(accepted=[attempt_id])
    assert (response.forget, response.start) == ((attempt_id,), ())


def test_a_withdrawn_offer_does_not_use_up_a_retry(setup: Setup) -> None:
    caller = setup.caller()
    job_id, _ = setup.assign(execution={"retries": 1})
    for _ in range(3):
        setup.clock.advance(20)
        setup.hub.check_once()
        caller.sync()
        assert setup.scheduler.schedule_once() == [job_id]
    attempt_id = setup.attempt(job_id).id
    caller.sync(accepted=[attempt_id])
    caller.sync(attempts=[ended(attempt_id, "FAILED", exit_code=1)])
    assert setup.job(job_id).status is JobStatus.RETRY_WAIT


def test_a_started_attempt_is_never_withdrawn(setup: Setup) -> None:
    caller = setup.caller()
    job_id, attempt_id = setup.start(caller)  # Whether the last answer arrived is unknown.
    setup.clock.advance(1000)
    setup.hub.check_once()
    assert setup.job(job_id).status is JobStatus.STARTING
    assert setup.held() == 1
    # The worker never got to know that it may start: it still can.
    assert caller.sync(accepted=[attempt_id]).start == (attempt_id,)


def test_an_attempt_that_the_worker_lost_is_not_declared_over(setup: Setup) -> None:
    caller = setup.caller()
    job_id, attempt_id = setup.start(caller)
    caller.sync(attempts=[{"attempt_id": attempt_id, "pid": 7, "process_start_identity": "x"}])
    setup.clock.advance(5)
    lost = caller.sync().adopt[0]
    assert (lost.attempt_id, lost.pid, lost.process_start_identity) == (attempt_id, 7, "x")
    assert lost.started_ago == 5
    assert setup.job(job_id).status is JobStatus.RUNNING
    assert setup.held() == 1
    end = ended(attempt_id, "INTERRUPTED", exit_code=None, termination_reason="daemon_lost")
    caller.sync(attempts=[end])
    job = setup.job(job_id)
    assert job.status is JobStatus.INTERRUPTED
    assert job.error_message == "The worker 'box' stopped unexpectedly during the job."


class TestCancelling:
    def test_before_it_was_accepted(self, setup: Setup) -> None:
        caller = setup.caller()
        job_id, attempt_id = setup.assign()
        caller.sync()
        setup.jobs.cancel(job_id)
        # At once, as no process can exist, even if the worker never calls again.
        assert setup.job(job_id).status is JobStatus.CANCELLED
        response = caller.sync(accepted=[attempt_id])
        assert (response.forget, response.start) == ((attempt_id,), ())

    def test_when_the_order_to_start_was_lost(self, setup: Setup) -> None:
        caller = setup.caller()
        job_id, attempt_id = setup.start(caller)
        setup.jobs.cancel(job_id)
        assert setup.job(job_id).status is JobStatus.CANCELLING
        response = caller.sync(accepted=[attempt_id])
        assert (response.forget, response.start) == ((attempt_id,), ())
        assert setup.job(job_id).status is JobStatus.CANCELLED

    def test_while_it_runs(self, setup: Setup) -> None:
        caller = setup.caller()
        job_id, attempt_id = setup.start(caller)
        running = {"attempt_id": attempt_id, "pid": 7}
        caller.sync(attempts=[running])
        setup.jobs.cancel(job_id)
        for _ in range(2):
            assert caller.sync(attempts=[running]).stop == (attempt_id,)
        assert setup.held() == 1
        caller.sync(attempts=[ended(attempt_id, "CANCELLED", exit_code=-15)])
        assert setup.job(job_id).status is JobStatus.CANCELLED

    def test_a_process_that_started_meanwhile_is_recorded(self, setup: Setup) -> None:
        caller = setup.caller()
        job_id, attempt_id = setup.start(caller)
        setup.jobs.cancel(job_id)
        assert caller.sync(attempts=[{"attempt_id": attempt_id, "pid": 7}]).stop == (attempt_id,)
        assert setup.job(job_id).status is JobStatus.CANCELLING
        assert setup.attempt(job_id).pid == 7

    def test_nobody_asked_for_it(self, setup: Setup) -> None:
        caller = setup.caller()
        job_id, attempt_id = setup.start(caller)
        caller.sync(attempts=[ended(attempt_id, "CANCELLED", exit_code=-15)])
        assert setup.job(job_id).status is JobStatus.INTERRUPTED


def test_refusal_fails_the_attempt(setup: Setup) -> None:
    caller = setup.caller()
    job_id, attempt_id = setup.assign()
    assert caller.sync(refused={attempt_id: "no such thing"}).forget == (attempt_id,)
    job = setup.job(job_id)
    assert job.status is JobStatus.FAILED
    assert "no such thing" in (job.error_message or "")


def test_pausing_is_recognised_by_the_exit_code(setup: Setup) -> None:
    caller = setup.caller()
    job_id, attempt_id = setup.start(caller, execution={"pausable": True})
    caller.sync(attempts=[{"attempt_id": attempt_id, "pid": 7}])
    setup.jobs.pause(job_id)
    assert setup.jobs.pause_requested(attempt_id)
    caller.sync(attempts=[ended(attempt_id, "FAILED", exit_code=75)])
    assert setup.job(job_id).status is JobStatus.PAUSED


def test_unknown_attempts_are_stopped_and_forgotten(setup: Setup) -> None:
    caller = setup.caller()
    response = caller.sync(attempts=[{"attempt_id": "x"}, ended("y")], accepted=["z"])
    assert response == SyncResponse(stop=("x",), forget=("y", "z"))


def test_a_leaving_worker_gets_nothing_and_counts_as_offline(setup: Setup) -> None:
    caller = setup.caller()
    job_id, _ = setup.assign()
    assert caller.sync(leaving=True) == SyncResponse()
    assert setup.job(job_id).status is JobStatus.QUEUED
    assert not setup.hub.is_online("box")
    assert setup.scheduler.schedule_once() == []


class TestIdentity:
    def test_delayed_requests_are_ignored(self, setup: Setup) -> None:
        caller = setup.caller()
        job_id, attempt_id = setup.assign()
        caller.sync()
        caller.sequence -= 2
        with pytest.raises(ConflictError):
            caller.sync(accepted=[attempt_id])
        assert setup.job(job_id).status is JobStatus.SCHEDULED

    def test_the_later_process_wins(self, setup: Setup) -> None:
        old = setup.caller()
        new = Caller(setup.hub)
        new.session, new.machine = "box-2", old.machine
        new.sync()
        for _ in range(2):
            with pytest.raises(WorkerReplacedError):
                old.sync()
        new.sync()

    def test_another_machine_cannot_answer_for_running_jobs(self, setup: Setup) -> None:
        caller = setup.caller()
        job_id, attempt_id = setup.start(caller)
        impostor = Caller(setup.hub)
        impostor.session, impostor.machine = "box-2", "other"
        with pytest.raises(WorkerElsewhereError):
            impostor.sync()
        assert setup.job(job_id).status is JobStatus.STARTING
        # The right one is not disturbed. Once it is done, the other may take over.
        caller.sync(attempts=[ended(attempt_id)])
        impostor.sync()

    def test_versions_that_do_not_fit(self, setup: Setup) -> None:
        with pytest.raises(WorkerIncompatibleError):
            setup.caller().sync(protocol=2)

    def test_one_worker_cannot_touch_the_attempts_of_another(self, setup: Setup) -> None:
        owner = setup.caller()
        other = setup.caller("other", gpus=("GPU-s",))
        job_id, attempt_id = setup.start(owner)
        assert other.sync(attempts=[ended(attempt_id)]).forget == (attempt_id,)
        assert setup.job(job_id).status is JobStatus.STARTING
        with pytest.raises(NotFoundError):
            setup.hub.append_log("other", attempt_id, LogStream.STDOUT, offset=0, data=b"x")

    def test_a_request_that_waited_while_the_worker_was_replaced(self, setup: Setup) -> None:
        caller = setup.caller()
        with setup.database.read() as uow:
            worker = uow.workers.get("box")
        errors: list[Exception] = []

        def call() -> None:
            try:
                caller.sync()
            except NotFoundError as exc:
                errors.append(exc)

        thread = threading.Thread(target=call)
        with setup.hub._link("box").lock:
            thread.start()
            thread.join(0.2)
            assert thread.is_alive()
            setup.hub.add(worker)
        thread.join(10)
        assert len(errors) == 1


class TestTelemetry:
    def test_freshness(self, setup: Setup) -> None:
        caller = setup.caller()
        assert setup.hub.fleet().of("box").freshness is Freshness.FRESH
        setup.clock.advance(6)
        assert setup.hub.fleet().of("box").freshness is Freshness.STALE
        # It is connected, but its own readings are old.
        caller.sync(telemetry={"sampled_ago": 60, "gpus": []})
        assert setup.hub.is_online("box")
        assert setup.hub.fleet().of("box").freshness is Freshness.STALE

    def test_a_gpu_has_one_owner(
        self, setup: Setup, provider: FakeHardwareProvider, telemetry: TelemetryCollector
    ) -> None:
        provider.add_gpu("GPU-r")
        telemetry.collect_once()
        setup.caller(gpus=("GPU-r", "GPU-s"))
        snapshot = setup.hub.fleet().of("box").snapshot
        assert snapshot is not None
        assert [item.device.uuid for item in snapshot.devices] == ["GPU-s"]
        assert "already used by the daemon's own machine" in snapshot.problems[0]
        with setup.database.read() as uow:
            assert uow.gpus.get("GPU-r").worker is None

    def test_a_gpu_can_move(self, setup: Setup) -> None:
        setup.caller()
        setup.clock.advance(10)
        setup.caller("other")
        with setup.database.read() as uow:
            assert uow.gpus.get("GPU-r").worker == "other"


class TestManaging:
    def test_tokens(self, setup: Setup) -> None:
        workers: WorkerManager = setup.workers
        _, token = workers.add("box")
        assert workers.authenticate(token) == "box"
        with pytest.raises(ConflictError):
            workers.add("box")
        _, renewed = workers.renew_token("box")
        assert workers.authenticate(renewed) == "box"
        for wrong in (token, "", "gqw_x"):
            with pytest.raises(AuthenticationError):
                workers.authenticate(wrong)
        workers.remove("box")
        with pytest.raises(AuthenticationError):
            workers.authenticate(renewed)

    @pytest.mark.parametrize("name", ["", "local", "ANY", "a b", "-x", "x" * 65, "a/b", "a\n"])
    def test_names(self, setup: Setup, name: str) -> None:
        with pytest.raises(InvalidWorkerError):
            setup.workers.add(name)

    def test_disabling_keeps_new_jobs_away(self, setup: Setup) -> None:
        setup.caller()
        setup.workers.set_enabled("box", enabled=False)
        setup.submit()
        assert setup.scheduler.schedule_once() == []
        setup.workers.set_enabled("box", enabled=True)
        assert len(setup.scheduler.schedule_once()) == 1

    def test_removal_needs_force_while_there_are_jobs(self, setup: Setup) -> None:
        caller = setup.caller()
        job_id, _ = setup.start(caller)
        with pytest.raises(ConflictError):
            setup.workers.remove("box")
        setup.workers.remove("box", force=True)
        assert setup.job(job_id).status is JobStatus.INTERRUPTED
        assert setup.held() == 0
        with pytest.raises(NotFoundError):
            caller.sync()

    def test_jobs_can_only_ask_for_known_workers(self, setup: Setup) -> None:
        with pytest.raises(InvalidJobError, match="must be one of: local, any"):
            setup.submit()


def test_unstarted_work_from_before_a_restart_is_taken_back(
    setup: Setup, make_hub: Callable[[], WorkerHub]
) -> None:
    caller = setup.caller()
    job_id, attempt_id = setup.assign()
    hub = make_hub()
    hub.check_once()  # The worker still has time to call.
    assert setup.job(job_id).status is JobStatus.SCHEDULED
    caller.hub = hub
    assert caller.sync().offers[0].attempt_id == attempt_id
    other = make_hub()
    setup.clock.advance(16)
    other.check_once()
    assert setup.job(job_id).status is JobStatus.QUEUED
