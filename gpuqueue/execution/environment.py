"""Building the environment of a workload."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

from gpuqueue.constants import ENV_PREFIX
from gpuqueue.domain import Job, JobAttempt

ATTEMPT_VARIABLE: Final = f"{ENV_PREFIX}ATTEMPT_ID"

# Everything else in the daemon's environment is withheld, because it may be secret.
_INHERITED: Final = frozenset(
    {
        "CUDA_HOME",
        "CUDA_PATH",
        "HOME",
        "LANG",
        "LD_LIBRARY_PATH",
        "LOGNAME",
        "PATH",
        "SHELL",
        "TMPDIR",
        "TZ",
        "USER",
    }
)


def build_environment(
    job: Job,
    attempt: JobAttempt,
    *,
    inherited: Mapping[str, str],
    also_inherit: Sequence[str],
    progress_url: str,
    progress_token: str,
    gpu_environment: Mapping[str, str],
    ca_file: Path | None = None,
) -> dict[str, str]:
    """Combine inherited, job, GPU, and managed variables, in increasing precedence."""
    if not attempt.gpu_uuids:
        raise ValueError("an attempt must have a GPU before it can run")
    allowed = _INHERITED.union(also_inherit)
    environment = {
        name: value
        for name, value in inherited.items()
        if (name in allowed or name.startswith("LC_")) and not name.startswith(ENV_PREFIX)
    }
    environment.update(job.spec.environment)
    environment.update(gpu_environment)
    environment.update(
        {
            f"{ENV_PREFIX}GPU_COUNT": str(len(attempt.gpu_uuids)),
            f"{ENV_PREFIX}JOB_ID": job.id,
            ATTEMPT_VARIABLE: attempt.id,
            f"{ENV_PREFIX}PROGRESS_URL": progress_url,
            f"{ENV_PREFIX}PROGRESS_TOKEN": progress_token,
        }
    )
    if ca_file is not None:
        environment[f"{ENV_PREFIX}CA_FILE"] = str(ca_file.resolve())
    # Per GPU. Only what was promised, never a guess: programs use it to limit themselves.
    if (reserved := job.spec.resources.vram_mb) is not None:
        environment[f"{ENV_PREFIX}RESERVED_MEMORY_MB"] = str(reserved)
    return environment
