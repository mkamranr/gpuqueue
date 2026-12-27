"""Killing the daemon at awkward moments."""

import os
import signal
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest

from gpuqueue.config import DatabaseConfig
from gpuqueue.database import Database
from gpuqueue.sdk import JobStatus
from tests.execution.bench import is_running
from tests.integration.support import Daemon, python, wait_running


@pytest.fixture
def daemon(tmp_path: Path) -> Iterator[Daemon]:
    Path(os.environ["HOME"]).mkdir()
    daemon = Daemon(tmp_path)
    yield daemon
    daemon.kill()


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
