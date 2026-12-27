from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gpuqueue import __version__
from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.core import JobLifecycle, ResourceManager, Scheduler
from gpuqueue.domain import AttemptStatus, JobStatus
from gpuqueue.hardware.fake import FakeHardwareProvider
from tests.api.support import error, submit

GPUS = "/api/v1/gpus"


@pytest.fixture
def client(components: Components, provider: FakeHardwareProvider) -> TestClient:
    provider.add_gpu("GPU-a", used_memory_mb=1000)
    provider.add_gpu("GPU-b")
    components.telemetry.collect_once()
    return TestClient(create_app(components, api_key=None), base_url="http://127.0.0.1")


def reserve(components: Components, job_id: str, gpu: str, now: Any) -> None:
    with components.database.write() as uow:
        JobLifecycle(uow, now=now).schedule(job_id, expected=JobStatus.QUEUED, gpu_uuids=[gpu])


def test_gpu_details(client: TestClient, components: Components, now: Any) -> None:
    reserve(components, submit(client, resources={"vram_gb": 2}), "GPU-a", now)
    reserve(components, submit(client, resources={"vram_gb": 1}), "GPU-a", now)
    items = client.get(GPUS).json()["items"]
    assert [item["uuid"] for item in items] == ["GPU-a", "GPU-b"]
    assert client.get(f"{GPUS}/GPU-a").json() == items[0]
    assert items[0] == {
        "uuid": "GPU-a",
        "worker": None,
        "index": 0,
        "name": "Fake GPU",
        "total_memory_mb": 24576,
        "enabled": True,
        "last_seen_at": "2026-01-01T12:00:00Z",
        "reservations": {"count": 2, "declared_memory_mb": 3072, "exclusive": False},
        "telemetry": {
            "status": "ok",
            "detail": None,
            "sampled_at": "2026-01-01T12:00:00Z",
            "metrics": {
                "used_memory_mb": 1000,
                "free_memory_mb": 23576,
                # The device does not report these; null is not zero.
                "gpu_utilization_percent": None,
                "memory_utilization_percent": None,
                "temperature_celsius": None,
                "power_watts": None,
            },
        },
    }


def test_telemetry_is_honest_about_trouble(
    client: TestClient, components: Components, provider: FakeHardwareProvider, clock: Any
) -> None:
    clock.advance(6)
    assert client.get(f"{GPUS}/GPU-a").json()["telemetry"]["status"] == "stale"
    provider.unavailable_reason = "No driver."
    components.telemetry.collect_once()
    telemetry = client.get(f"{GPUS}/GPU-a").json()["telemetry"]
    assert (telemetry["status"], telemetry["detail"]) == ("unavailable", "No driver.")
    assert telemetry["metrics"] is None


def test_disabling_affects_only_new_jobs(
    client: TestClient, components: Components, now: Any
) -> None:
    running = submit(client)
    reserve(components, running, "GPU-a", now)
    for _ in range(2):
        response = client.post(f"{GPUS}/GPU-a/disable")
        assert (response.status_code, response.json()["enabled"]) == (200, False)
    assert client.get(f"/api/v1/jobs/{running}").json()["status"] == "SCHEDULED"

    dispatched: list[Any] = []

    class Dispatcher:
        def dispatch(self, _job: Any, attempt: Any) -> None:
            dispatched.append(attempt.gpu_uuid)

    scheduler = Scheduler(
        components.database,
        telemetry=components.telemetry.state,
        resources=ResourceManager(components.settings.gpu),
        dispatcher=Dispatcher(),
        config=components.settings.scheduler,
        retry_delay=components.settings.execution.retry_delay,
        clock=lambda: now,
    )
    pinned = submit(client, resources={"vram_gb": 1, "gpu": "GPU-a"})
    submit(client)
    scheduler.schedule_once()
    assert dispatched == ["GPU-b"]
    assert client.get(f"/api/v1/jobs/{pinned}").json()["status"] == "WAITING"

    components.telemetry.collect_once()  # Rediscovery must not undo the choice.
    assert client.get(f"{GPUS}/GPU-a").json()["enabled"] is False
    assert client.post(f"{GPUS}/GPU-a/enable").json()["enabled"] is True
    scheduler.schedule_once()
    assert dispatched == ["GPU-b", "GPU-a"]


def test_unknown_gpu(client: TestClient) -> None:
    error(client.get(f"{GPUS}/GPU-x"), 404, "NOT_FOUND")
    error(client.post(f"{GPUS}/GPU-x/enable"), 404, "NOT_FOUND")
    error(client.post(f"{GPUS}/GPU-x/disable"), 404, "NOT_FOUND")


def test_version_and_info(client: TestClient, components: Components) -> None:
    assert client.get("/api/v1/version").json() == {"version": __version__, "api_version": "v1"}
    info = client.get("/api/v1/system/info")
    assert info.json()["gpu_driver_version"] == "fake"
    assert info.json()["started_at"] == "2026-01-01T12:00:00Z"
    assert info.json()["job_limits"]["max_retries"] == 3
    # Paths and other settings are nobody's business.
    assert str(components.settings.database.path.parent) not in info.text


def test_metrics(client: TestClient, components: Components, now: Any) -> None:
    fresh = client.get("/api/v1/system/metrics").json()
    nothing = {"count": 0, "mean_seconds": None, "max_seconds": None, "last_seconds": None}
    assert fresh["execution"]["durations"] == nothing
    assert set(fresh["jobs_by_status"]) == {status.value for status in JobStatus}

    reserve(components, submit(client, resources={"vram_gb": 2}), "GPU-a", now)
    reserve(components, submit(client, resources={"vram_gb": 1, "exclusive": True}), "GPU-b", now)
    submit(client)
    components.metrics.attempt_finished(AttemptStatus.FAILED, seconds=1)
    components.metrics.attempt_finished(AttemptStatus.COMPLETED, seconds=3)
    components.metrics.attempt_finished(AttemptStatus.CANCELLED, seconds=None)
    components.metrics.attempt_recovered()
    components.metrics.attempt_recovered()
    components.metrics.set_surviving_attempts(1)

    body = client.get("/api/v1/system/metrics").json()
    assert (body["jobs_by_status"]["SCHEDULED"], body["jobs_by_status"]["QUEUED"]) == (2, 1)
    assert body["reservations"] == {
        "count": 2,
        "declared_memory_mb": 3072,
        "exclusive_count": 1,
    }
    assert body["execution"]["durations"] == {
        "count": 2,
        "mean_seconds": 2,
        "max_seconds": 3,
        "last_seconds": 3,
    }
    assert body["execution"]["finished_attempts"] == {
        "COMPLETED": 1,
        "FAILED": 1,
        "CANCELLED": 1,
        "PAUSED": 0,
        "TIMED_OUT": 0,
        "INTERRUPTED": 0,
    }
    assert body["recovery"] == {"interrupted_attempts": 2, "surviving_attempts": 1}
    assert [gpu["uuid"] for gpu in body["gpus"]] == ["GPU-a", "GPU-b"]


def test_scheduler_measurements(
    client: TestClient, components: Components, monkeypatch: pytest.MonkeyPatch, now: Any
) -> None:
    class Dispatcher:
        def dispatch(self, *_: Any) -> None: ...

    scheduler = Scheduler(
        components.database,
        telemetry=components.telemetry.state,
        resources=ResourceManager(components.settings.gpu),
        dispatcher=Dispatcher(),
        config=components.settings.scheduler,
        retry_delay=components.settings.execution.retry_delay,
        metrics=components.metrics,
        clock=lambda: now + timedelta(seconds=7),
    )
    submit(client)
    assert len(scheduler.schedule_once()) == 1
    with monkeypatch.context() as patch:
        patch.setattr(components.database, "read", lambda: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            scheduler.schedule_once()
    body = client.get("/api/v1/system/metrics").json()["scheduler"]
    assert (body["cycles"]["count"], body["failed_cycles"]) == (2, 1)
    assert (body["delays"]["count"], body["delays"]["last_seconds"]) == (1, 7)
