from datetime import datetime

from gpuqueue.config import ExecutionConfig, GPUConfig
from gpuqueue.core import JobLifecycle, JobManager, ProgressTokens
from gpuqueue.database import Database
from gpuqueue.domain import JobSpec, JobStatus
from gpuqueue.execution.environment import build_environment


def test_precedence_and_secrecy(database: Database, now: datetime) -> None:
    manager = JobManager(
        database, execution=ExecutionConfig(), gpu=GPUConfig(), progress_tokens=ProgressTokens()
    )
    submitted = manager.submit(
        JobSpec.model_validate(
            {
                "command": ["x"],
                "resources": {"vram_gb": 1},
                "environment": {"MODEL": "sdxl", "LANG": "C"},
            }
        )
    )
    with database.write() as uow:
        uow.gpus.upsert(uuid="GPU-a", current_index=3, name="T", total_memory_mb=9999, now=now)
        job, attempt = JobLifecycle(uow, now=now).schedule(
            submitted.id, expected=JobStatus.QUEUED, gpu_uuids=["GPU-a"]
        )
    inherited = {
        "PATH": "/bin",
        "LANG": "en",
        "LC_ALL": "en",
        "AWS_SECRET_ACCESS_KEY": "hunter2",
        "HF_HOME": "/models",
        "GPUQUEUE_DATABASE__URL": "sqlite:////secret",
        "CUDA_VISIBLE_DEVICES": "0,1,2",
    }
    assert build_environment(
        job,
        attempt,
        inherited=inherited,
        also_inherit=["HF_HOME", "GPUQUEUE_DATABASE__URL"],
        progress_url="http://x/progress",
        progress_token="t",  # noqa: S106
        gpu_environment={"CUDA_VISIBLE_DEVICES": "GPU-a", "GPUQUEUE_JOB_ID": "forged"},
    ) == {
        "PATH": "/bin",
        "LANG": "C",
        "LC_ALL": "en",
        "HF_HOME": "/models",
        "MODEL": "sdxl",
        "CUDA_VISIBLE_DEVICES": "GPU-a",
        "GPUQUEUE_JOB_ID": job.id,
        "GPUQUEUE_ATTEMPT_ID": attempt.id,
        "GPUQUEUE_PROGRESS_URL": "http://x/progress",
        "GPUQUEUE_PROGRESS_TOKEN": "t",
        "GPUQUEUE_RESERVED_MEMORY_MB": "1024",
        "GPUQUEUE_GPU_COUNT": "1",
    }
