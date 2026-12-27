"""Startup recovery with real leftover processes."""

import os
import signal
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from gpuqueue.core import JobLifecycle
from gpuqueue.domain import JobStatus
from gpuqueue.execution import AttemptRecovery
from gpuqueue.execution.proc import boot_id, start_identity
from tests.execution.bench import DEADLINE, Bench, is_running


@contextmanager
def leftover(command: str = "exec sleep 600", **environment: str) -> Iterator[int]:
    process = subprocess.Popen(
        ["/bin/sh", "-c", f"echo; {command}"],
        start_new_session=True,
        stdout=subprocess.PIPE,
        env={"PATH": os.environ["PATH"], **environment},
    )
    assert process.stdout is not None
    process.stdout.read(1)
    try:
        yield process.pid
    finally:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        process.stdout.close()


def crash_after_start(bench: Bench, pid: int | None, identity: str | None) -> str:
    """Leave behind what a daemon killed at this point would."""
    job_id = bench.submit(retries=3)
    _, attempt = bench.schedule(job_id)
    with bench.database.write() as uow:
        lifecycle = JobLifecycle(uow, now=datetime.now(UTC))
        lifecycle.advance(job_id, expected=JobStatus.SCHEDULED, target=JobStatus.STARTING)
        if pid is not None:
            uow.attempts.record_process(
                attempt.id,
                pid=pid,
                pgid=pid,
                process_start_identity=identity,
                now=datetime.now(UTC),
            )
            lifecycle.advance(job_id, expected=JobStatus.STARTING, target=JobStatus.RUNNING)
    return job_id


def recover(bench: Bench) -> None:
    """Do what the daemon does when it starts, once."""
    recovery = AttemptRecovery(bench.database, config=bench.config)
    recovery.start()
    recovery.stop()


def test_lost_attempt_is_interrupted_and_its_gpu_released(bench: Bench) -> None:
    with leftover() as pid:
        identity = start_identity(pid)
    job_id = crash_after_start(bench, pid, identity)
    recover(bench)
    assert bench.result(job_id) == (JobStatus.INTERRUPTED, None, "daemon_lost")
    assert bench.held() == 0


def test_surviving_process_keeps_its_gpu_until_it_is_gone(bench: Bench) -> None:
    with leftover() as pid:
        job_id = crash_after_start(bench, pid, start_identity(pid))
        recover(bench)
        assert bench.manager.get(job_id).job.status is JobStatus.RUNNING
        assert bench.held() == 1
        assert start_identity(pid) is not None  # Never signalled.
    recover(bench)
    assert bench.manager.get(job_id).job.status is JobStatus.INTERRUPTED


def test_reused_pid_is_not_mistaken_for_the_job(bench: Bench) -> None:
    with leftover() as pid:
        identity = start_identity(pid)
        assert identity is not None
        boot, ticks = identity.split(":")
        job_id = crash_after_start(bench, pid, f"{boot}:{int(ticks) - 1}")
        recover(bench)
        assert bench.manager.get(job_id).job.status is JobStatus.INTERRUPTED
        assert start_identity(pid) == identity


def test_reboot_means_the_process_is_gone(bench: Bench) -> None:
    with leftover() as pid:
        identity = start_identity(pid)
        assert identity is not None
        job_id = crash_after_start(bench, pid, "earlier-boot:" + identity.split(":")[1])
        recover(bench)
        assert bench.manager.get(job_id).job.status is JobStatus.INTERRUPTED


@pytest.mark.parametrize("recorded", [True, False])
def test_process_found_by_its_environment(bench: Bench, recorded: bool) -> None:
    """The daemon died before recording the PID, or only a child in another session is left."""
    job_id = crash_after_start(bench, 2**22 + 1 if recorded else None, None)
    attempt = bench.manager.get(job_id).latest_attempt
    assert attempt is not None
    with leftover(GPUQUEUE_ATTEMPT_ID=attempt.id):
        recover(bench)
        assert bench.held() == 1
    recover(bench)
    assert bench.held() == 0


def test_child_of_a_dead_leader_counts_as_surviving(bench: Bench) -> None:
    with leftover("sleep 600 & exit 0") as pid:
        job_id = crash_after_start(bench, pid, start_identity(pid))
        recover(bench)
        assert bench.manager.get(job_id).job.status is JobStatus.RUNNING


def test_requested_cancellation_is_honoured(bench: Bench) -> None:
    job_id = bench.submit()
    bench.schedule(job_id)
    bench.manager.cancel(job_id)
    recover(bench)
    assert bench.manager.get(job_id).job.status is JobStatus.CANCELLED


def test_gpu_is_released_as_soon_as_the_survivor_ends(bench: Bench) -> None:
    recovery = AttemptRecovery(bench.database, config=bench.config, metrics=bench.metrics)
    with leftover() as pid:
        job_id = crash_after_start(bench, pid, start_identity(pid))
        recovery.start()
        recovery.stop()
        assert bench.held() == 1
        assert bench.metrics.snapshot().surviving_attempts == 1
    recovery.check_once()  # No restart needed.
    assert bench.held() == 0
    assert bench.result(job_id) == (JobStatus.INTERRUPTED, None, "daemon_lost")
    snapshot = bench.metrics.snapshot()
    assert (snapshot.surviving_attempts, snapshot.recovered_attempts) == (0, 1)


def is_gone(pid: int) -> bool:
    """Wait for a signal to take effect."""
    for _ in range(1000):
        if not is_running(pid):
            return True
        time.sleep(0.01)
    return False


def test_cancelling_a_survivor_escalates_to_sigkill(bench: Bench, clock: Any) -> None:
    recovery = AttemptRecovery(bench.database, config=bench.config, monotonic=clock.monotonic)
    with leftover("trap '' TERM; while :; do sleep 600; done") as pid:
        job_id = crash_after_start(bench, pid, start_identity(pid))
        recovery.start()
        recovery.stop()
        bench.manager.cancel(job_id)
        recovery.check_once()  # SIGTERM, which the job ignores.
        clock.advance(DEADLINE - 1)
        recovery.check_once()
        assert is_running(pid)
        clock.advance(1)
        recovery.check_once()
        assert is_gone(pid)
        for _ in range(1000):
            recovery.check_once()
            if not bench.held():
                break
            time.sleep(0.01)
    assert bench.result(job_id) == (JobStatus.CANCELLED, None, "cancelled")


def test_survivor_is_held_to_its_timeout(bench: Bench) -> None:
    now = datetime.now(UTC)
    recovery = AttemptRecovery(bench.database, config=bench.config, clock=lambda: now)
    with leftover() as pid:
        job_id = crash_after_start(bench, pid, start_identity(pid))
        recovery.start()
        recovery.stop()
        now += timedelta(seconds=3590)
        recovery.check_once()
        assert is_running(pid)
        now += timedelta(seconds=20)
        recovery.check_once()
        assert is_gone(pid)
    recovery.check_once()
    detail = bench.manager.get(job_id)
    assert detail.job.status is JobStatus.QUEUED  # It has retries left.
    assert bench.result(job_id)[2] == "timeout"


def test_session_that_may_belong_to_another_is_never_signalled(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The leader is gone, so nothing proves that its PID was not used again since."""
    signalled: list[object] = []
    monkeypatch.setattr(
        "gpuqueue.execution.recovery.signal_process", lambda *arguments: signalled.append(arguments)
    )
    monkeypatch.setattr("gpuqueue.execution.recovery.start_identity", lambda pid: None)
    recovery = AttemptRecovery(bench.database, config=bench.config)
    with leftover() as pid:
        job_id = crash_after_start(bench, pid, f"{boot_id()}:1")
        recovery.start()
        recovery.stop()
        bench.manager.cancel(job_id)
        recovery.check_once()
        assert bench.held() == 1
        assert signalled == []


@pytest.mark.parametrize(
    ("retry", "expected"), [(False, JobStatus.INTERRUPTED), (True, JobStatus.QUEUED)]
)
def test_lost_jobs_are_only_retried_if_configured(
    bench: Bench, retry: bool, expected: JobStatus
) -> None:
    job_id = crash_after_start(bench, None, None)
    config = bench.config.model_copy(update={"retry_interrupted": retry})
    recovery = AttemptRecovery(bench.database, config=config)
    recovery.start()
    recovery.stop()
    assert bench.manager.get(job_id).job.status is expected
    assert bench.held() == 0


def test_attempt_whose_supervisor_fails_is_taken_over(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    recovery = AttemptRecovery(bench.database, config=bench.config)
    monkeypatch.setattr(bench.executor, "_on_supervision_lost", recovery.watch)

    def explode(_self: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr("gpuqueue.execution.supervisor.ProcessSupervisor.run", explode)
    job_id = bench.run("time.sleep(600)")
    for _ in range(1000):
        recovery.check_once()
        if not bench.held():
            break
        time.sleep(0.01)
    assert bench.manager.get(job_id).job.status is JobStatus.INTERRUPTED
