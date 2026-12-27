"""The client against a real daemon over HTTP, with fake GPUs and real processes."""

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from gpuqueue import GPUQueue
from gpuqueue.sdk import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    JobStatus,
    NotFoundError,
)
from tests.integration.support import KEY

EXAMPLES = Path(__file__).parents[2] / "examples"


@pytest.fixture
def queue(endpoint: str) -> Iterator[GPUQueue]:
    with GPUQueue(endpoint, api_key=KEY) as queue:
        yield queue


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_job_from_submission_to_logs(queue: GPUQueue, tmp_path: Path) -> None:
    flag = tmp_path / "flag"
    code = (
        "import pathlib, sys\n"
        f"flag = pathlib.Path({str(flag)!r}); print('run', flush=True)\n"
        "if not flag.exists(): flag.touch(); sys.exit(3)"
    )
    receipt = queue.submit(python(code), working_dir=tmp_path, vram_gb=1, idempotency_key="k")
    assert (
        queue.submit(python(code), working_dir=tmp_path, vram_gb=1, idempotency_key="k").id
        == receipt.id
    )
    job = queue.wait(receipt.id, timeout=20, poll_interval=0.05)
    assert job.status is JobStatus.FAILED
    assert job.latest_attempt is not None
    assert job.latest_attempt.exit_code == 3

    assert queue.retry(receipt.id).status is JobStatus.QUEUED
    job = queue.wait(receipt.id, timeout=20, poll_interval=0.05)
    assert job.status is JobStatus.COMPLETED
    for attempt in (1, 2):
        assert queue.get_logs(receipt.id, attempt=attempt).text == "run\n"
    events = [event.event_type for event in queue.get_events(receipt.id, limit=100).items]
    assert (events[0], events[-1]) == ("job.submitted", "resource.released")
    page = queue.list_jobs(status="COMPLETED")
    assert [item.id for item in page.items] == [receipt.id]


def test_cancelling(queue: GPUQueue, tmp_path: Path) -> None:
    receipt = queue.submit(python("import time; time.sleep(600)"), working_dir=tmp_path, vram_gb=1)
    queue.cancel(receipt.id)
    assert queue.wait(receipt.id, timeout=20, poll_interval=0.05).status is JobStatus.CANCELLED
    with pytest.raises(ConflictError):
        queue.cancel(receipt.id)


def test_errors(queue: GPUQueue, endpoint: str) -> None:
    with pytest.raises(NotFoundError):
        queue.get_job("nope")
    with pytest.raises(InvalidRequestError, match="vram_gb"):
        queue.submit(["x"])
    with pytest.raises(InvalidRequestError, match=r"body\.resources\.vram_gb"):
        queue.submit(["x"], vram_gb=-1)
    with GPUQueue(endpoint) as anonymous:
        assert anonymous.health().status == "ok"
        with pytest.raises(AuthenticationError):
            anonymous.list_jobs()


def test_gpus_and_system(queue: GPUQueue, tmp_path: Path) -> None:
    receipt = queue.submit(python(""), working_dir=tmp_path, vram_gb=1)
    queue.wait(receipt.id, timeout=20, poll_interval=0.05)
    (gpu,) = queue.list_gpus()
    assert queue.get_gpu(gpu.uuid).total_memory_mb == 24576
    assert queue.disable_gpu(gpu.uuid).enabled is False
    assert queue.enable_gpu(gpu.uuid).enabled is True
    assert queue.version().api_version == "v1"
    assert queue.system_info().gpu_driver_version == "fake"
    assert queue.system_metrics().jobs_by_status["COMPLETED"] == 1


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("basic/submit_and_wait.py", "COMPLETED: no errors\nGPU-a\n"),
        ("progress_reporting/watch.py", "COMPLETED: 100%\n"),
        ("priority/order.py", "Ran:       high, normal, low\n"),
    ],
)
def test_examples(endpoint: str, tmp_path: Path, script: str, expected: str) -> None:
    (tmp_path / "home").mkdir()  # Where jobs without a working directory start.
    result = subprocess.run(
        [sys.executable, EXAMPLES / script],
        env=os.environ | {"GPUQUEUE_ENDPOINT": endpoint, "GPUQUEUE_API_KEY": KEY},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith(expected), result.stdout
