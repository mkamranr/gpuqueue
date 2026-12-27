"""Running real processes, without sleeping to wait for them."""

import json
import os
import select
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gpuqueue.config import ExecutionConfig, GPUConfig
from gpuqueue.core import JobLifecycle, JobManager, ProgressTokens
from gpuqueue.database import Database
from gpuqueue.domain import EventType, Job, JobAttempt, JobSpec, JobStatus
from gpuqueue.execution import LogStore, ProcessExecutor
from gpuqueue.execution.proc import read_process
from gpuqueue.metrics import RuntimeMetrics

DEADLINE = 20
PRELUDE = """
import json, os, signal, subprocess, sys, time
def ready(*values):
    with open("ready", "w") as pipe:
        pipe.write(json.dumps(values) + "\\n")
"""


def is_running(pid: int) -> bool:
    info = read_process(pid)
    return info is not None and info.alive


class Bench:
    """Submits Python snippets and runs them on one fake GPU through the real executor."""

    def __init__(self, database: Database, directory: Path) -> None:
        self.database = database
        self.directory = directory
        self.config = ExecutionConfig(
            log_directory=directory / "logs",
            termination_grace_seconds=DEADLINE,
            retry_backoff_seconds=0,
        )
        self.logs = LogStore(self.config.log_directory, max_bytes=100_000)
        self.metrics = RuntimeMetrics()
        tokens = ProgressTokens()
        self.executor = ProcessExecutor(
            database,
            logs=self.logs,
            config=self.config,
            api_url="http://127.0.0.1:1/api/v1",
            progress_tokens=tokens,
            metrics=self.metrics,
        )
        self.manager = JobManager(
            database,
            execution=self.config,
            gpu=GPUConfig(),
            progress_tokens=tokens,
            on_cancelling=self.executor.request_cancellation,
        )
        os.mkfifo(directory / "ready")
        # Holding the read end open lets the workload open the write end without blocking.
        self._ready = os.open(directory / "ready", os.O_RDONLY | os.O_NONBLOCK)
        with database.write() as uow:
            uow.gpus.upsert(
                uuid="GPU-a",
                current_index=0,
                name="Test",
                total_memory_mb=24576,
                now=datetime.now(UTC),
            )

    def submit(self, code: str = "", *, command: list[str] | None = None, **execution: Any) -> str:
        return self.manager.submit(
            JobSpec.model_validate(
                {
                    "command": command or [sys.executable, "-c", PRELUDE + code],
                    "working_dir": str(self.directory),
                    "resources": {"vram_gb": 1},
                    "execution": execution,
                }
            )
        ).id

    def schedule(self, job_id: str) -> tuple[Job, JobAttempt]:
        with self.database.write() as uow:
            return JobLifecycle(uow, now=datetime.now(UTC)).schedule(
                job_id, expected=JobStatus.QUEUED, gpu_uuids=["GPU-a"]
            )

    def start(self, code: str = "", **options: Any) -> str:
        job_id = self.submit(code, **options)
        self.executor.dispatch(*self.schedule(job_id))
        return job_id

    def wait_ready(self) -> list[Any]:
        """Return what the workload passed to ``ready``."""
        assert select.select([self._ready], [], [], DEADLINE)[0], "the workload never got ready"
        values: list[Any] = json.loads(os.read(self._ready, 4096))
        return values

    def wait_finished(self) -> None:
        for thread in threading.enumerate():
            if thread.name.startswith("attempt-"):
                thread.join(DEADLINE)
                assert not thread.is_alive(), "the attempt never finished"

    def run(self, code: str = "", **options: Any) -> str:
        job_id = self.start(code, **options)
        self.wait_finished()
        return job_id

    def result(self, job_id: str) -> tuple[JobStatus, int | None, str | None]:
        detail = self.manager.get(job_id)
        assert detail.latest_attempt is not None
        attempt = detail.latest_attempt
        return detail.job.status, attempt.exit_code, attempt.termination_reason

    def output(self, job_id: str, stream: str = "stdout", attempt: int = 1) -> str:
        return self.logs.read(f"{job_id}/{attempt}/{stream}", offset=0, limit=10**7).text

    def held(self) -> int:
        with self.database.read() as uow:
            return len(uow.reservations.list_held())

    def events(self, job_id: str) -> list[EventType]:
        with self.database.read() as uow:
            return [event.event_type for event in uow.events.list_for_job(job_id).items]

    def close(self) -> None:
        self.executor.stop()
        os.close(self._ready)
