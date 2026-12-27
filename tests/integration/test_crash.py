"""Killing the daemon at awkward moments."""

import os
import signal
import socket
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest

from gpuqueue import GPUQueue
from gpuqueue.config import DatabaseConfig
from gpuqueue.database import Database
from gpuqueue.sdk import JobStatus
from tests.execution.bench import is_running

SCRIPT = Path(__file__).with_name("daemon_process.py")


class Daemon:
    def __init__(self, directory: Path) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            self.port = listener.getsockname()[1]
        self.directory = directory
        self.log = directory / "daemon.log"
        self.process: subprocess.Popen[bytes] | None = None
        self.queue: GPUQueue | None = None

    def start(self) -> GPUQueue:
        environment = os.environ | {
            "GPUQUEUE_SERVER__PORT": str(self.port),
            "GPUQUEUE_DATABASE__URL": f"sqlite:///{self.directory}/gpuqueue.db",
            "GPUQUEUE_EXECUTION__LOG_DIRECTORY": str(self.directory / "logs"),
            "GPUQUEUE_SECURITY__AUTHENTICATION_ENABLED": "false",
            "GPUQUEUE_SCHEDULER__INTERVAL_MS": "20",
            "GPUQUEUE_GPU__TELEMETRY_INTERVAL_SECONDS": "0.05",
            "PYTHONPATH": str(SCRIPT.parents[2]),
        }
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(
                [sys.executable, SCRIPT], env=environment, stdout=log, stderr=log
            )
        self.queue = GPUQueue(f"http://127.0.0.1:{self.port}", read_retries=6)
        self.queue.health()  # Repeated until the daemon answers.
        return self.queue

    def kill(self, signum: signal.Signals = signal.SIGKILL) -> None:
        if self.queue is not None:
            self.queue.close()
        if self.process is not None:
            self.process.send_signal(signum)
            self.process.wait(30)
            self.process = None


@pytest.fixture
def daemon(tmp_path: Path) -> Iterator[Daemon]:
    Path(os.environ["HOME"]).mkdir()
    daemon = Daemon(tmp_path)
    yield daemon
    daemon.kill()


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def wait_running(queue: GPUQueue, job_id: str) -> int:
    for _ in range(400):
        job = queue.get_job(job_id)
        if job.status is JobStatus.RUNNING:
            assert job.latest_attempt is not None
            assert job.latest_attempt.pid is not None
            return job.latest_attempt.pid
        time.sleep(0.05)
    raise AssertionError("the job never started")


def test_survivor_keeps_its_gpu_and_can_still_be_cancelled(daemon: Daemon) -> None:
    queue = daemon.start()
    survivor = queue.submit(python("import time; time.sleep(600)"), vram_gb=20).id
    pid = wait_running(queue, survivor)
    waiting = queue.submit(python("print('ran')"), vram_gb=20).id
    daemon.kill()
    queue = daemon.start()
    try:
        assert is_running(pid)
        assert queue.get_job(survivor).status is JobStatus.RUNNING
        assert queue.system_metrics().recovery.surviving_attempts == 1
        for _ in range(20):  # Many scheduling cycles.
            assert queue.get_job(waiting).status in (JobStatus.QUEUED, JobStatus.WAITING)
            time.sleep(0.02)
        queue.cancel(survivor)
        assert queue.wait(survivor, timeout=20, poll_interval=0.1).status is JobStatus.CANCELLED
        assert not is_running(pid)
        assert queue.wait(waiting, timeout=20, poll_interval=0.1).status is JobStatus.COMPLETED
    finally:
        if is_running(pid):
            os.kill(pid, signal.SIGKILL)


def test_nothing_is_lost_or_run_twice_over_repeated_crashes(daemon: Daemon) -> None:
    ran = daemon.directory / "ran"
    queue = daemon.start()
    # Appending one short line is atomic.
    jobs = [
        queue.submit(
            python(f"import time; open({str(ran)!r}, 'a').write('{number}\\n'); time.sleep(0.1)"),
            vram_gb=5,
        ).id
        for number in range(24)
    ]
    for pause in (0.05, 0.3, 0.2, 0.4):
        time.sleep(pause)
        daemon.kill()
        queue = daemon.start()
    statuses = Counter(queue.wait(job_id, timeout=30, poll_interval=0.1).status for job_id in jobs)
    assert set(statuses) <= {JobStatus.COMPLETED, JobStatus.INTERRUPTED}
    assert statuses[JobStatus.COMPLETED] > 0
    runs = Counter(ran.read_text().split())
    assert max(runs.values()) == 1
    assert all(queue.get_events(job_id).items for job_id in jobs)
    daemon.kill(signal.SIGTERM)

    database = Database(DatabaseConfig(url=f"sqlite:///{daemon.directory}/gpuqueue.db"))
    try:
        with database.read() as uow:
            assert uow.reservations.list_held() == []
            assert uow.attempts.list_in_progress() == []
    finally:
        database.dispose()
    assert '"level": "error"' not in daemon.log.read_text()
