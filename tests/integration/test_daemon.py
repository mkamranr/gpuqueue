"""The assembled daemon, with fake GPUs and real processes."""

import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gpuqueue.config import ServerConfig, Settings
from gpuqueue.daemon import build_app, local_api_url
from gpuqueue.database import Database
from gpuqueue.exceptions import DaemonAlreadyRunningError
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.locks import exclusive_lock

JOBS = "/api/v1/jobs"


def until[T](probe: Callable[[], T | None]) -> T:
    """Observe the daemon from outside, as a client would."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if (value := probe()) is not None:
            return value
        threading.Event().wait(0.02)
    raise AssertionError("the expected state was never reached")


def test_jobs_run_end_to_end(database: Database, tmp_path: Path) -> None:
    settings = Settings.model_validate(
        {
            "gpu": {"telemetry_interval_seconds": 0.05, "stale_telemetry_seconds": 5},
            "scheduler": {"interval_ms": 20},
            "execution": {"log_directory": str(tmp_path / "logs"), "retry_backoff_seconds": 0.1},
        }
    )
    provider = FakeHardwareProvider()
    provider.add_gpu("GPU-a")
    app = build_app(settings, database, provider=provider, api_key=None)

    def submit(client: TestClient, code: str, **changes: Any) -> str:
        body = {
            "command": [sys.executable, "-c", code],
            "working_dir": str(tmp_path),
            "resources": {"vram_gb": 20},
        }
        body |= changes
        job_id: str = client.post(JOBS, json=body).raise_for_status().json()["id"]
        return job_id

    def reaches(client: TestClient, job_id: str, status: str) -> dict[str, Any]:
        def probe() -> dict[str, Any] | None:
            job: dict[str, Any] = client.get(f"{JOBS}/{job_id}").json()
            return job if job["status"] == status else None

        return until(probe)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        first = submit(client, "import time; print('up', flush=True); time.sleep(600)")
        reaches(client, first, "RUNNING")
        second = submit(client, "print('second')")
        reaches(client, second, "WAITING")  # The GPU cannot hold both.
        client.post(f"{JOBS}/{first}/cancel").raise_for_status()
        reaches(client, first, "CANCELLED")
        reaches(client, second, "COMPLETED")
        logs = client.get(f"{JOBS}/{second}/logs").json()
        assert (logs["attempt"], logs["text"]) == (1, "second\n")

        flaky = submit(
            client,
            f"import os, sys; p = {str(tmp_path / 'flag')!r}\n"
            "if not os.path.exists(p): open(p, 'w').close(); sys.exit(1)",
            execution={"retries": 1},
        )
        assert reaches(client, flaky, "COMPLETED")["latest_attempt"]["attempt_number"] == 2

        last = submit(client, "import time; time.sleep(600)")
        reaches(client, last, "RUNNING")
    with database.read() as uow:
        assert uow.jobs.get(last).status == "INTERRUPTED"
        assert uow.reservations.list_held() == []


def test_only_one_daemon_per_database(tmp_path: Path) -> None:
    path = tmp_path / "new" / "gpuqueue.db"
    with (
        exclusive_lock(path),
        pytest.raises(DaemonAlreadyRunningError),
        exclusive_lock(path),
    ):
        pass
    with exclusive_lock(path):
        pass


def test_link_to_a_database_is_locked_too(tmp_path: Path) -> None:
    link = tmp_path / "link.db"
    link.symlink_to(tmp_path / "gpuqueue.db")
    with (
        exclusive_lock(tmp_path / "gpuqueue.db"),
        pytest.raises(DaemonAlreadyRunningError),
        exclusive_lock(link),
    ):
        pass


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", "http://127.0.0.1:8765/api/v1"),
        ("0.0.0.0", "http://127.0.0.1:8765/api/v1"),  # noqa: S104
        ("::", "http://[::1]:8765/api/v1"),
        ("gpu-box", "http://gpu-box:8765/api/v1"),
    ],
)
def test_jobs_are_given_a_reachable_address(host: str, expected: str) -> None:
    assert local_api_url(ServerConfig(host=host)) == expected
