"""Shared by the integration tests."""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from gpuqueue import GPUQueue
from gpuqueue.sdk import JobStatus

KEY = "k" * 40
"""API key of the ``endpoint`` fixture's daemon."""

SCRIPT = Path(__file__).with_name("daemon_process.py")


class Daemon:
    """The real daemon in its own process, with the fake GPU ``GPU-a``."""

    def __init__(self, directory: Path) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            self.port = listener.getsockname()[1]
        self.directory = directory
        self.log = directory / "daemon.log"
        self.process: subprocess.Popen[bytes] | None = None
        self.queue: GPUQueue | None = None

    def start(self, **extra: str) -> GPUQueue:
        environment = os.environ | {
            "GPUQUEUE_SERVER__PORT": str(self.port),
            "GPUQUEUE_DATABASE__URL": f"sqlite:///{self.directory}/gpuqueue.db",
            "GPUQUEUE_EXECUTION__LOG_DIRECTORY": str(self.directory / "logs"),
            "GPUQUEUE_SECURITY__AUTHENTICATION_ENABLED": "false",
            "GPUQUEUE_SCHEDULER__INTERVAL_MS": "20",
            "GPUQUEUE_GPU__TELEMETRY_INTERVAL_SECONDS": "0.05",
            "PYTHONPATH": str(SCRIPT.parents[2]),
            **extra,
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
