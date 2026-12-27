"""A job that uses two GPUs, on a real daemon with fake ones."""

import sys
from pathlib import Path

import pytest

from gpuqueue.sdk import GPUQueue
from tests.integration.support import KEY


@pytest.fixture
def gpu_uuids() -> tuple[str, ...]:
    return ("GPU-a", "GPU-b", "GPU-c")


def test_the_program_sees_exactly_its_gpus(endpoint: str, tmp_path: Path) -> None:
    code = "import os; print(os.environ['CUDA_VISIBLE_DEVICES'], os.environ['GPUQUEUE_GPU_COUNT'])"
    with GPUQueue(endpoint, api_key=KEY) as queue:
        queue.disable_gpu("GPU-b")
        job_id = queue.submit(
            [sys.executable, "-c", code], working_dir=tmp_path, vram_gb=20, gpu_count=2
        ).id
        job = queue.wait(job_id, timeout=20, poll_interval=0.05)
        assert job.status == "COMPLETED"
        assert job.latest_attempt
        assert job.latest_attempt.gpu_uuids == ["GPU-a", "GPU-c"]
        assert queue.get_logs(job_id).text == "GPU-a,GPU-c 2\n"
        assert all(gpu.reservations.count == 0 for gpu in queue.list_gpus())

        queue.submit(["true"], working_dir=tmp_path, vram_gb=20, gpu_count=3)
        [item] = queue.queue().waiting
        assert (item.gpu_count, item.reason) == (3, "NOT_ENOUGH_GPUS")
        assert item.details == {"gpus_needed": 3, "gpus_suitable": 2}
