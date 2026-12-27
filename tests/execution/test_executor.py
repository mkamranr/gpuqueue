"""The executor with real processes and a real database."""

import os
import signal
import sys
import threading
from typing import Any

import pytest

from gpuqueue.core import JobLifecycle
from gpuqueue.domain import AttemptStatus, EventType, Job, JobAttempt, JobStatus, LogStream
from gpuqueue.exceptions import AuthenticationError, DatabaseError, DispatchError
from gpuqueue.execution.process_runner import ManagedProcess
from gpuqueue.execution.supervisor import StopRequest
from tests.execution.bench import Bench, is_running

IGNORE_TERM = "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
SLEEP = "time.sleep(600)\n"


def test_successful_job(bench: Bench) -> None:
    job_id = bench.run(
        "print('hello'); print('oops', file=sys.stderr)\n"
        "print(os.getcwd(), os.environ['CUDA_VISIBLE_DEVICES'], sys.stdin.read() == '')"
    )
    assert bench.result(job_id) == (JobStatus.COMPLETED, 0, "exited")
    assert bench.output(job_id) == f"hello\n{bench.directory} GPU-a True\n"
    assert bench.output(job_id, "stderr") == "oops\n"
    assert bench.held() == 0
    assert bench.events(job_id)[-5:] == [
        EventType.RESOURCE_RESERVED,
        EventType.JOB_STARTING,
        EventType.JOB_STARTED,
        EventType.JOB_COMPLETED,
        EventType.RESOURCE_RELEASED,
    ]


def test_process_identity_and_log_sizes_are_recorded(bench: Bench) -> None:
    job_id = bench.run("print(os.getpid(), os.getpgrp(), os.getsid(0))")
    attempt = bench.manager.get(job_id).latest_attempt
    assert attempt is not None
    assert bench.output(job_id) == f"{attempt.pid} {attempt.pid} {attempt.pid}\n"
    assert attempt.pgid == attempt.pid
    assert attempt.process_start_identity is not None
    with bench.database.read() as uow:
        sizes = {log.stream: log.size_bytes for log in uow.logs.list_for_attempt(attempt.id)}
    assert sizes == {LogStream.STDOUT: len(bench.output(job_id)), LogStream.STDERR: 0}


def test_environment_values_are_not_recorded_in_events(bench: Bench) -> None:
    job_id = bench.run()
    with bench.database.read() as uow:
        events = uow.events.list_for_job(job_id).items
    (starting,) = [event for event in events if event.event_type is EventType.JOB_STARTING]
    assert "PATH" in starting.payload["environment_variables"]
    assert os.environ["PATH"] not in str(starting.payload)


def test_job_receives_a_working_progress_token(bench: Bench) -> None:
    job_id = bench.start(
        "ready(os.environ['GPUQUEUE_PROGRESS_URL'], os.environ['GPUQUEUE_PROGRESS_TOKEN'])\n"
        + SLEEP
    )
    url, token = bench.wait_ready()
    assert url == f"http://127.0.0.1:1/api/v1/jobs/{job_id}/progress"
    attempt = bench.manager.get(job_id).latest_attempt
    assert attempt is not None
    assert bench.manager.authenticate_attempt(job_id, token) == attempt.id
    with bench.database.read() as uow:
        assert token not in str(uow.events.list_for_job(job_id).items)
    bench.manager.cancel(job_id)
    bench.wait_finished()
    with pytest.raises(AuthenticationError):
        bench.manager.authenticate_attempt(job_id, token)


def test_measurements(bench: Bench) -> None:
    bench.run("sys.exit(1)", retries=1)  # A failure, even though the job is queued again.
    bench.run()
    bench.run(command=["/no/such/program"])
    snapshot = bench.metrics.snapshot()
    assert snapshot.finished_attempts[AttemptStatus.FAILED] == 2
    assert snapshot.finished_attempts[AttemptStatus.COMPLETED] == 1
    assert snapshot.execution_durations.count == 2  # The last one never ran.


def test_failures(bench: Bench) -> None:
    job_id = bench.run("sys.exit(3)")
    assert bench.result(job_id) == (JobStatus.FAILED, 3, "exited")
    job_id = bench.run("os.kill(os.getpid(), signal.SIGSEGV)")
    assert bench.result(job_id) == (JobStatus.FAILED, -signal.SIGSEGV, "signalled")
    assert "SIGSEGV" in (bench.manager.get(job_id).job.error_message or "")
    assert bench.held() == 0


def test_command_that_cannot_start_is_not_retried(bench: Bench) -> None:
    job_id = bench.run(command=["/no/such/program"], retries=2)
    assert bench.result(job_id) == (JobStatus.FAILED, None, "launch_failed")
    message = bench.manager.get(job_id).job.error_message or ""
    assert "No such file or directory: '/no/such/program'" in message
    assert bench.held() == 0


def test_shell_syntax_is_not_interpreted(bench: Bench) -> None:
    job_id = bench.run(command=["/bin/echo", "$HOME; touch pwned"])
    assert bench.output(job_id) == "$HOME; touch pwned\n"


def test_large_output_neither_blocks_nor_grows_without_bound(bench: Bench) -> None:
    job_id = bench.run("for i in range(300_000): print(i)")
    assert bench.result(job_id)[0] is JobStatus.COMPLETED
    assert len(bench.output(job_id)) <= 100_000
    assert bench.output(job_id).endswith("\n299999\n")


def test_cancellation_ends_the_whole_process_group(bench: Bench) -> None:
    job_id = bench.start(
        "child = subprocess.Popen(['sleep', '600'])\nready(os.getpid(), child.pid)\n" + SLEEP
    )
    pids = bench.wait_ready()
    assert bench.held() == 1
    assert bench.manager.cancel(job_id).status is JobStatus.CANCELLING
    bench.wait_finished()
    assert bench.result(job_id) == (JobStatus.CANCELLED, -signal.SIGTERM, "cancelled")
    assert not any(map(is_running, pids))
    assert bench.held() == 0


def test_clean_exit_during_cancellation_is_still_cancelled(bench: Bench) -> None:
    job_id = bench.start("signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\nready()\n" + SLEEP)
    bench.wait_ready()
    bench.manager.cancel(job_id)
    bench.wait_finished()
    assert bench.result(job_id) == (JobStatus.CANCELLED, 0, "cancelled")


def test_escalation_to_sigkill(bench: Bench) -> None:
    job_id = bench.start(
        IGNORE_TERM + "ready(os.getpid())\n" + SLEEP, termination_grace_seconds=0.2
    )
    (pid,) = bench.wait_ready()
    bench.manager.cancel(job_id)
    bench.wait_finished()
    assert bench.result(job_id) == (JobStatus.CANCELLED, -signal.SIGKILL, "cancelled")
    assert not is_running(pid)


def test_child_in_another_process_group_is_terminated(bench: Bench) -> None:
    job_id = bench.start(
        "child = subprocess.Popen(['sleep', '600'], process_group=0)\nready(child.pid)\n" + SLEEP
    )
    (child,) = bench.wait_ready()
    bench.manager.cancel(job_id)
    bench.wait_finished()
    assert not is_running(child)


def test_child_left_behind_is_ended_before_the_gpu_is_released(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child ignores SIGTERM and holds the output pipes open."""
    alive_at_release: list[bool] = []
    real = JobLifecycle.conclude

    def conclude(self: JobLifecycle, job_id: str, **options: Any) -> Any:
        alive_at_release.append(is_running(child))
        return real(self, job_id, **options)

    monkeypatch.setattr(JobLifecycle, "conclude", conclude)
    job_id = bench.start(
        "code = 'import signal,time; signal.signal(15, signal.SIG_IGN); print(1, flush=True);"
        " time.sleep(600)'\n"
        "child = subprocess.Popen([sys.executable, '-c', code])\n"
        "ready(child.pid)\n",
        termination_grace_seconds=0.2,
    )
    (child,) = bench.wait_ready()
    bench.wait_finished()
    assert bench.result(job_id) == (JobStatus.COMPLETED, 0, "exited")
    assert alive_at_release == [False]


def test_gpu_stays_reserved_while_termination_is_unconfirmed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulates a process that survives SIGKILL, as one stuck in a driver call does."""
    stuck, killed_twice, kills = threading.Event(), threading.Event(), []
    real_members, real_signal = ManagedProcess.live_members, ManagedProcess.signal

    def live_members(self: ManagedProcess) -> Any:
        return real_members(self) if stuck.is_set() else [object()]

    def send(self: ManagedProcess, signum: signal.Signals) -> None:
        monkeypatch.setattr(ManagedProcess, "live_members", real_members)
        real_signal(self, signum)
        monkeypatch.setattr(ManagedProcess, "live_members", live_members)
        if signum is signal.SIGKILL:
            kills.append(signum)
            if len(kills) == 2:
                killed_twice.set()

    monkeypatch.setattr("gpuqueue.execution.supervisor._KILL_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(ManagedProcess, "signal", send)
    monkeypatch.setattr(ManagedProcess, "live_members", live_members)
    job_id = bench.start("ready()\n" + SLEEP, termination_grace_seconds=0)
    bench.wait_ready()
    bench.manager.cancel(job_id)
    assert killed_twice.wait(20)
    assert bench.manager.get(job_id).job.status is JobStatus.CANCELLING
    assert bench.held() == 1
    stuck.set()
    bench.wait_finished()
    assert bench.held() == 0


def test_timeout(bench: Bench) -> None:
    job_id = bench.run(SLEEP, timeout_seconds=1)
    assert bench.result(job_id) == (JobStatus.TIMED_OUT, -signal.SIGTERM, "timeout")
    assert bench.held() == 0


def test_retries_until_the_limit(bench: Bench) -> None:
    job_id = bench.run("print('try'); sys.exit(1)", retries=1)
    assert bench.manager.get(job_id).job.status is JobStatus.QUEUED
    assert bench.held() == 0
    bench.executor.dispatch(*bench.schedule(job_id))
    bench.wait_finished()
    assert bench.manager.get(job_id).job.status is JobStatus.FAILED
    assert [bench.output(job_id, attempt=number) for number in (1, 2)] == ["try\n"] * 2


def test_retry_can_be_cancelled_while_the_previous_attempt_winds_down(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the old attempt's cleanup used to discard the new attempt's entry."""
    concluded, may_clean_up = threading.Event(), threading.Event()
    real = bench.executor._execute

    def execute(job: Job, attempt: JobAttempt, request: StopRequest) -> None:
        real(job, attempt, request)
        if attempt.attempt_number == 1:
            concluded.set()
            may_clean_up.wait(20)

    monkeypatch.setattr(bench.executor, "_execute", execute)
    job_id = bench.start(
        "if os.path.exists('flag'): ready(); time.sleep(600)\n"
        "open('flag', 'w').close(); sys.exit(1)",
        retries=1,
    )
    assert concluded.wait(20)
    (first,) = [thread for thread in threading.enumerate() if thread.name.startswith("attempt-")]
    bench.executor.dispatch(*bench.schedule(job_id))
    bench.wait_ready()
    may_clean_up.set()
    first.join(20)
    bench.manager.cancel(job_id)
    bench.wait_finished()
    assert bench.result(job_id)[0] is JobStatus.CANCELLED


def test_cancelled_before_launch_never_runs(bench: Bench) -> None:
    job_id = bench.submit("open('ran', 'w')")
    scheduled = bench.schedule(job_id)
    bench.manager.cancel(job_id)
    bench.executor.dispatch(*scheduled)
    bench.wait_finished()
    assert bench.result(job_id) == (JobStatus.CANCELLED, None, "cancelled")
    assert not (bench.directory / "ran").exists()
    assert bench.held() == 0


def test_cancelled_during_launch(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    real = ManagedProcess.__init__

    def launch(self: ManagedProcess, *args: Any, **options: Any) -> None:
        real(self, *args, **options)
        bench.manager.cancel(job_id)

    job_id = bench.submit(SLEEP)
    monkeypatch.setattr(ManagedProcess, "__init__", launch)
    bench.executor.dispatch(*bench.schedule(job_id))
    bench.wait_finished()
    assert bench.result(job_id) == (JobStatus.CANCELLED, -signal.SIGTERM, "cancelled")


def test_no_process_survives_a_launch_that_is_reported_as_failed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[int] = []

    def fail(pid: int) -> int:
        started.append(pid)
        raise OSError(24, "Too many open files")

    with monkeypatch.context() as patch:
        patch.setattr(os, "pidfd_open", fail)
        job_id = bench.run(SLEEP)
    assert bench.result(job_id)[2] == "launch_failed"
    assert started
    assert not is_running(started[0])


def test_process_is_stopped_if_its_start_cannot_be_recorded(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_options: object) -> None:
        raise DatabaseError("disk full")

    monkeypatch.setattr(bench.executor, "_record_running", fail)
    # Both one that is still running and one that has already ended well.
    for code in (SLEEP, ""):
        job_id = bench.run(code)
        assert bench.result(job_id)[0::2] == (JobStatus.FAILED, "start_not_recorded")
    assert bench.held() == 0


def test_database_trouble_at_the_end_is_waited_out(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    failures = iter([True, True])
    real = JobLifecycle.conclude

    def flaky(self: JobLifecycle, job_id: str, **options: Any) -> Any:
        if next(failures, False):
            raise DatabaseError("locked")
        return real(self, job_id, **options)

    monkeypatch.setattr(JobLifecycle, "conclude", flaky)
    assert bench.result(bench.run())[0] is JobStatus.COMPLETED


def test_shutdown_interrupts_jobs_and_refuses_new_ones(bench: Bench) -> None:
    job_id = bench.start("ready(os.getpid())\n" + SLEEP, retries=3)
    (pid,) = bench.wait_ready()
    waiting = bench.schedule(bench.submit())
    bench.executor.stop()
    assert bench.result(job_id) == (JobStatus.INTERRUPTED, -signal.SIGTERM, "daemon_shutdown")
    assert not is_running(pid)
    with pytest.raises(DispatchError, match="shutting down"):
        bench.executor.dispatch(*waiting)


def test_no_descriptors_are_leaked(bench: Bench) -> None:
    bench.run()
    before = len(os.listdir("/proc/self/fd"))
    for command in ([sys.executable, "-c", ""], ["/no/such/program"]):
        bench.run(command=command)
    assert len(os.listdir("/proc/self/fd")) == before


def test_reaped_process_cannot_be_signalled() -> None:
    process = ManagedProcess(["true"], cwd="/", env={"PATH": os.environ["PATH"]})
    process.reap()
    with pytest.raises(RuntimeError, match="reaped"):
        process.signal(signal.SIGTERM)
