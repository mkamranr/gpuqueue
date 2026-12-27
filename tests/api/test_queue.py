from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.core import JobLifecycle, Outcome
from gpuqueue.domain import JobStatus
from gpuqueue.hardware.fake import FakeHardwareProvider
from tests.api.support import error, submit

QUEUE = "/api/v1/queue"


@pytest.fixture
def client(components: Components, provider: FakeHardwareProvider) -> TestClient:
    provider.add_gpu("GPU-a", used_memory_mb=1000)
    components.telemetry.collect_once()
    return TestClient(create_app(components, api_key=None), base_url="http://127.0.0.1")


def test_empty(client: TestClient) -> None:
    assert client.get(QUEUE).json() == {
        "assigned": [],
        "waiting": [],
        "waiting_total": 0,
        "retrying": [],
        "paused": [],
        "hold": None,
    }


def test_order_and_reasons(client: TestClient, components: Components, clock: Any) -> None:
    holder = submit(client, name="holder", resources={"vram_gb": 20})
    with components.database.write() as uow:
        JobLifecycle(uow, now=clock.utc()).schedule(
            holder, expected=JobStatus.QUEUED, gpu_uuids=["GPU-a"]
        )
    old = submit(client, name="old", priority="low", resources={"vram_gb": 8})
    clock.advance(600)
    components.telemetry.collect_once()
    submit(client, name="alone", resources={"vram_gb": 1, "exclusive": True})
    submit(client, name="small", priority="high", resources={"vram_gb": 1})
    clock.advance(1)
    submit(client, name="huge", resources={"vram_gb": 100})

    body = client.get(QUEUE).json()
    [assigned] = body["assigned"]
    assert assigned["job"]["id"] == holder
    assert (assigned["gpu_uuid"], assigned["reserved_memory_mb"]) == ("GPU-a", 20480)

    # Ten minutes raised "old" by two levels, level with "small", which is younger.
    waiting = {item["job"]["name"]: item for item in body["waiting"]}
    assert list(waiting) == ["old", "small", "alone", "huge"]
    assert waiting["old"]["job"]["id"] == old
    assert (waiting["old"]["priority_raised_by"], waiting["small"]["priority_raised_by"]) == (2, 0)

    assert waiting["small"]["reason"] is None  # It fits, so it is about to start.
    assert waiting["small"]["gpus"] == []
    assert waiting["old"]["reason"] == "NO_ELIGIBLE_GPU"
    assert waiting["old"]["gpus"] == [
        {
            "gpu": "GPU-a",
            "code": "INSUFFICIENT_MEMORY",
            "required_mb": 8192,
            "available_mb": 24576 - 1000 - 20480 - 1536,
            "usable_mb": None,
        }
    ]
    assert waiting["alone"]["exclusive"] is True
    assert waiting["alone"]["gpus"][0]["code"] == "IN_USE"
    assert waiting["huge"]["gpus"][0]["code"] == "EXCEEDS_CAPACITY"
    assert waiting["huge"]["gpus"][0]["usable_mb"] == 24576 - 1536


def test_limit_applies_to_waiting_jobs(client: TestClient) -> None:
    for _ in range(3):
        submit(client)
    body = client.get(QUEUE, params={"limit": 2}).json()
    assert (len(body["waiting"]), body["waiting_total"]) == (2, 3)
    error(client.get(QUEUE, params={"limit": 0}), 422, "VALIDATION_ERROR")


def test_unknown_gpu_state_is_the_reason(client: TestClient, clock: Any) -> None:
    submit(client)
    clock.advance(6)
    [waiting] = client.get(QUEUE).json()["waiting"]
    assert waiting["reason"] == "TELEMETRY_STALE"


def test_jobs_between_attempts(client: TestClient, components: Components, clock: Any) -> None:
    job_id = submit(client, execution={"retries": 1})
    with components.database.write() as uow:
        lifecycle = JobLifecycle(uow, now=clock.utc())
        lifecycle.schedule(job_id, expected=JobStatus.QUEUED, gpu_uuids=["GPU-a"])
        lifecycle.conclude(
            job_id,
            target=JobStatus.FAILED,
            outcome=Outcome(termination_reason="dispatch_failed", error_message="No."),
            retry_delay=lambda _failed: 30,
        )
    body = client.get(QUEUE).json()
    assert (body["assigned"], body["waiting"]) == ([], [])
    assert body["retrying"][0]["id"] == job_id
    due = (clock.utc() + timedelta(seconds=30)).isoformat().replace("+00:00", "Z")
    assert body["retrying"][0]["retry_at"] == due
