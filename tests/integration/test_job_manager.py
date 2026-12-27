import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from gpuqueue.config import ExecutionConfig, GPUConfig
from gpuqueue.core import JobManager, ProgressTokens
from gpuqueue.core.job_manager import _fingerprint
from gpuqueue.database import Database
from gpuqueue.domain import JobSpec
from gpuqueue.exceptions import InvalidJobError


def spec(**changes: Any) -> JobSpec:
    return JobSpec.model_validate({"command": ["python"], "resources": {"vram_gb": 1}} | changes)


def problems(caught: pytest.ExceptionInfo[InvalidJobError]) -> list[str]:
    return [problem["field"] for problem in caught.value.details["problems"]]


def test_server_limits_are_recorded_at_submission(job_manager: JobManager) -> None:
    execution = job_manager.get(job_manager.submit(spec()).id).job.spec.execution
    assert execution.timeout_seconds == 3600
    assert execution.termination_grace_seconds == 10


def test_requested_limits_are_kept(job_manager: JobManager) -> None:
    requested = {
        "timeout_seconds": 5,
        "termination_grace_seconds": 0,
        "retries": 3,
        "pausable": True,
    }
    job = job_manager.submit(spec(execution=requested))
    assert job.spec.execution.model_dump() == requested


def test_every_problem_is_reported_and_nothing_is_stored(
    job_manager: JobManager, tmp_path: Path
) -> None:
    with pytest.raises(InvalidJobError) as caught:
        job_manager.submit(
            spec(
                resources={},
                execution={"retries": 4},
                environment={"CUDA_VISIBLE_DEVICES": "1", "GPUQUEUE_TOKEN": "hunter2", "OK": ""},
                working_dir=str(tmp_path / "missing"),
            )
        )
    assert problems(caught) == [
        "resources.vram_gb",
        "execution.retries",
        "environment.CUDA_VISIBLE_DEVICES",
        "environment.GPUQUEUE_TOKEN",
        "working_dir",
    ]
    assert "hunter2" not in str(caught.value)
    assert job_manager.list().total == 0


def test_working_directory_must_be_a_directory(job_manager: JobManager, tmp_path: Path) -> None:
    file = tmp_path / "file"
    file.touch()
    with pytest.raises(InvalidJobError):
        job_manager.submit(spec(working_dir=str(file)))
    assert job_manager.submit(spec(working_dir=str(tmp_path))).spec.working_dir == str(tmp_path)


def test_unknown_vram_is_kept_as_unknown_when_allowed(database: Database) -> None:
    manager = JobManager(
        database,
        execution=ExecutionConfig(),
        gpu=GPUConfig(allow_unbounded_jobs=True),
        progress_tokens=ProgressTokens(),
    )
    assert manager.submit(spec(resources={})).spec.resources.vram_mb is None


def test_keys_used_before_the_upgrade_are_still_recognised(tmp_path: Path) -> None:
    """The fingerprint of a request that uses nothing new must stay what 0.3 calculated."""
    before = {
        "command": ["x"],
        "name": None,
        "working_dir": None,
        "resources": {
            "gpu": "auto",
            "vram_gb": 1.0,
            "cpu_cores": None,
            "system_ram_gb": None,
            "exclusive": False,
        },
        "priority": "normal",
        "execution": {"timeout_seconds": None, "retries": 0, "termination_grace_seconds": None},
        "environment": {},
        "metadata": {},
    }
    expected = hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest()
    plain = {"command": ["x"], "resources": {"vram_gb": 1}}
    assert _fingerprint(JobSpec.model_validate(plain)) == expected
    assert _fingerprint(JobSpec.model_validate(plain | {"group": "g"})) != expected
