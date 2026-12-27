"""Restricting where jobs may start."""

from pathlib import Path

import pytest

from gpuqueue.config import ExecutionConfig, GPUConfig
from gpuqueue.core import JobManager, ProgressTokens
from gpuqueue.core.working_dir import resolve_working_dir
from gpuqueue.database import Database
from gpuqueue.domain import JobSpec, JobStatus
from gpuqueue.exceptions import InvalidJobError
from tests.execution.bench import Bench


@pytest.fixture
def allowed(tmp_path: Path) -> Path:
    path = tmp_path / "allowed"
    path.mkdir()
    return path


@pytest.fixture
def manager(database: Database, allowed: Path) -> JobManager:
    return JobManager(
        database,
        execution=ExecutionConfig(),
        gpu=GPUConfig(),
        progress_tokens=ProgressTokens(),
        allowed_working_dirs=[allowed],
    )


def submit(manager: JobManager, path: Path | None) -> None:
    spec = {"command": ["x"], "working_dir": path and str(path), "resources": {"vram_gb": 1}}
    manager.submit(JobSpec.model_validate(spec))


def test_directories_inside_are_accepted(manager: JobManager, allowed: Path) -> None:
    (allowed / "project").mkdir()
    submit(manager, allowed)
    submit(manager, allowed / "project")


def test_everything_else_is_refused(manager: JobManager, allowed: Path, tmp_path: Path) -> None:
    (tmp_path / "allowed-not").mkdir()
    (allowed / "link").symlink_to(tmp_path)
    messages = set()
    for path in (
        tmp_path / "allowed-not",
        tmp_path / "absent",
        allowed / "..",
        allowed / "link",
    ):
        with pytest.raises(InvalidJobError) as caught:
            submit(manager, path)
        messages.add(str(caught.value))
    # The same for all, so that the answer does not reveal what exists elsewhere.
    assert len(messages) == 1
    with pytest.raises(InvalidJobError, match="is required"):
        submit(manager, None)


def test_circular_link_is_refused(manager: JobManager, allowed: Path) -> None:
    (allowed / "loop").symlink_to(allowed / "loop")
    with pytest.raises(InvalidJobError, match="not an existing directory"):
        submit(manager, allowed / "loop")


def test_link_changed_after_submission_is_not_followed(
    bench: Bench, allowed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench.executor, "_allowed_working_dirs", [allowed])
    bench.directory = allowed / "link"
    bench.directory.symlink_to(allowed)
    job_id = bench.submit("print('ran')")
    bench.directory.unlink()
    bench.directory.symlink_to(tmp_path)
    bench.executor.dispatch(*bench.schedule(job_id))
    bench.wait_finished()
    assert bench.result(job_id) == (JobStatus.FAILED, None, "launch_failed")
    assert bench.held() == 0


def test_no_restriction_by_default() -> None:
    assert resolve_working_dir("/anywhere", []) == "/anywhere"
    assert resolve_working_dir(None, []) == str(Path.home())
