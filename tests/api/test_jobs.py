from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.core import JobLifecycle, JobManager
from gpuqueue.database import Database
from gpuqueue.domain import JobStatus, LogStream
from gpuqueue.exceptions import DatabaseError
from gpuqueue.execution import LogStore
from tests.api.support import JOBS, MINIMAL, error, submit


@pytest.fixture
def client(components: Components) -> TestClient:
    # Behave like a real server: turn unexpected exceptions into responses.
    return TestClient(
        create_app(components, api_key=None),
        raise_server_exceptions=False,
        base_url="http://127.0.0.1",
    )


@pytest.fixture
def logs(components: Components) -> LogStore:
    return components.logs


def test_submit_and_retrieve(client: TestClient, tmp_path: Path) -> None:
    # The example from section 15.1 of the specification.
    request = {
        "name": "video-generation",
        "command": ["python", "generate.py"],
        "working_dir": str(tmp_path),
        "resources": {
            "gpu": "auto",
            "vram_gb": 12,
            "cpu_cores": 4,
            "system_ram_gb": 16,
            "exclusive": False,
        },
        "priority": "normal",
        "execution": {"timeout_seconds": 3600, "retries": 1, "termination_grace_seconds": 10},
        "environment": {"PYTHONUNBUFFERED": "1", "HF_TOKEN": "hunter2"},
        "metadata": {"application": "video-generation"},
    }
    accepted = client.post(JOBS, json=request)
    assert accepted.status_code == 202
    assert set(accepted.json()) == {"id", "status", "created_at"}
    assert accepted.json()["status"] == "QUEUED"
    assert accepted.json()["created_at"] == "2026-01-01T12:00:00Z"

    response = client.get(accepted.headers["Location"])
    assert response.status_code == 200
    assert "hunter2" not in response.text
    body = response.json()
    environment = request.pop("environment")
    assert body["execution"].pop("pausable") is False
    assert (body["resources"].pop("gpu_count"), body["resources"].pop("placement")) == (1, "any")
    assert body["resources"].pop("worker") == "local"
    assert {key: body[key] for key in request} == request
    assert body["environment_variables"] == sorted(environment)
    assert body["latest_attempt"] is None


def test_latest_attempt_is_shown(client: TestClient, database: Database, now: Any) -> None:
    job_id = submit(client)
    with database.write() as uow:
        uow.gpus.upsert(uuid="GPU-a", current_index=0, name="Test", total_memory_mb=24576, now=now)
        JobLifecycle(uow, now=now).schedule(job_id, expected=JobStatus.QUEUED, gpu_uuids=["GPU-a"])
    body = client.get(f"{JOBS}/{job_id}").json()
    assert body["status"] == "SCHEDULED"
    assert body["latest_attempt"]["attempt_number"] == 1
    assert body["latest_attempt"]["gpu_uuid"] == "GPU-a"


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"command": "python a.py"}, "body.command"),
        ({"command": []}, "body.command"),
        ({"priority": "urgent"}, "body.priority"),
        ({"shell": True}, "body.shell"),
        ({"environment": {"A=B": "hunter2"}}, "body.environment"),
    ],
)
def test_schema_violations(client: TestClient, change: dict[str, Any], field: str) -> None:
    response = client.post(JOBS, json=MINIMAL | change)
    body = error(response, 422, "VALIDATION_ERROR")
    assert [problem["field"] for problem in body["details"]["problems"]] == [field]
    assert "hunter2" not in response.text


def test_policy_violations(client: TestClient) -> None:
    body = error(client.post(JOBS, json={"command": ["x"]}), 400, "INVALID_JOB")
    assert body["details"]["problems"][0]["field"] == "resources.vram_gb"


def test_malformed_json(client: TestClient) -> None:
    response = client.post(JOBS, content="{", headers={"Content-Type": "application/json"})
    error(response, 400, "MALFORMED_REQUEST")


def test_browser_form_style_requests_are_refused(client: TestClient) -> None:
    """A web page can send text/plain to localhost without a CORS check; it must not work."""
    content = '{"command": ["x"], "resources": {"vram_gb": 1}}'
    response = client.post(JOBS, content=content, headers={"Content-Type": "text/plain"})
    error(response, 422, "VALIDATION_ERROR")
    assert client.get(JOBS).json()["pagination"]["total"] == 0


def test_list_filters_and_paginates(client: TestClient, clock: Any) -> None:
    ids = []
    for priority in ("low", "high", "low"):
        ids.append(submit(client, priority=priority))
        clock.advance(1)
    client.post(f"{JOBS}/{ids[0]}/cancel")

    body = client.get(JOBS, params={"limit": 1, "offset": 1}).json()
    assert [item["id"] for item in body["items"]] == [ids[1]]
    assert body["pagination"] == {"total": 3, "limit": 1, "offset": 1}
    assert "command" not in body["items"][0]

    def listed(**params: Any) -> list[str]:
        return [item["id"] for item in client.get(JOBS, params=params).json()["items"]]

    assert listed(status="CANCELLED") == [ids[0]]
    assert listed(status=["CANCELLED", "QUEUED"]) == ids[::-1]
    assert listed(priority="high") == [ids[1]]
    assert listed(created_after="2026-01-01T12:00:00Z") == [ids[2], ids[1]]
    assert listed(created_before="2026-01-01T16:00:01+04:00") == [ids[0]]


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 501},
        {"offset": -1},
        {"status": "DONE"},
        {"priority": "1"},
        {"created_after": "2026-01-01T12:00:00"},
    ],
)
def test_list_rejects_bad_parameters(client: TestClient, params: dict[str, Any]) -> None:
    error(client.get(JOBS, params=params), 422, "VALIDATION_ERROR")


def test_cancel_queued_job_then_again(client: TestClient) -> None:
    job_id = submit(client)
    response = client.post(f"{JOBS}/{job_id}/cancel")
    assert (response.status_code, response.json()["status"]) == (202, "CANCELLED")
    body = error(client.post(f"{JOBS}/{job_id}/cancel"), 409, "CONFLICT")
    assert body["details"]["status"] == "CANCELLED"


def test_cancel_scheduled_job_does_not_claim_termination(
    client: TestClient, database: Database, now: Any
) -> None:
    job_id = submit(client)
    with database.write() as uow:
        uow.gpus.upsert(uuid="GPU-a", current_index=0, name="Test", total_memory_mb=24576, now=now)
        JobLifecycle(uow, now=now).schedule(job_id, expected=JobStatus.QUEUED, gpu_uuids=["GPU-a"])
    for _ in range(2):
        response = client.post(f"{JOBS}/{job_id}/cancel")
        assert (response.status_code, response.json()["status"]) == (202, "CANCELLING")


def test_unknown_resources_and_methods(client: TestClient) -> None:
    error(client.get(f"{JOBS}/missing"), 404, "NOT_FOUND")
    error(client.post(f"{JOBS}/missing/cancel"), 404, "NOT_FOUND")
    error(client.get("/api/v1/nothing"), 404, "NOT_FOUND")
    error(client.delete(JOBS), 405, "METHOD_NOT_ALLOWED")


@pytest.mark.parametrize("failure", [DatabaseError("/secret/path"), RuntimeError("/secret/path")])
def test_internal_errors_reveal_nothing(
    client: TestClient,
    job_manager: JobManager,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
) -> None:
    def fail(**_: Any) -> Any:
        raise failure

    monkeypatch.setattr(job_manager, "list", fail)
    response = client.get(JOBS)
    error(response, 500, "INTERNAL_ERROR")
    assert "secret" not in response.text


class TestLogs:
    def test_reading(
        self, client: TestClient, database: Database, logs: LogStore, now: datetime
    ) -> None:
        job_id = submit(client)
        url = f"{JOBS}/{job_id}/logs"
        assert client.get(url).json() == {
            "attempt": 0,
            "stream": "stdout",
            "text": "",
            "offset": 0,
            "next_offset": 0,
            "end_offset": 0,
        }
        with database.write() as uow:
            uow.gpus.upsert(
                uuid="GPU-a", current_index=0, name="Test", total_memory_mb=24576, now=now
            )
            _, attempt = JobLifecycle(uow, now=now).schedule(
                job_id, expected=JobStatus.QUEUED, gpu_uuids=["GPU-a"]
            )
            uow.logs.create(attempt.id, LogStream.STDOUT, file_path="j/1/stdout", now=now)
        assert client.get(url).json()["attempt"] == 1  # Nothing has been written yet.
        writer = logs.create("j/1/stdout")
        writer.write(b"one\ntwo\nthree\n")
        writer.close()

        first = client.get(url, params={"limit": 4}).json()
        assert (first["text"], first["next_offset"], first["end_offset"]) == ("one\n", 4, 14)
        rest = client.get(url, params={"offset": 4}).json()
        assert (rest["text"], rest["next_offset"]) == ("two\nthree\n", 14)
        assert client.get(url, params={"tail": 1}).json()["text"] == "three\n"
        assert client.get(url, params={"stream": "stderr"}).json()["text"] == ""

    def test_invalid_requests(self, client: TestClient) -> None:
        error(client.get(f"{JOBS}/nope/logs"), 404, "NOT_FOUND")
        url = f"{JOBS}/{submit(client)}/logs"
        error(client.get(url, params={"attempt": 1}), 404, "NOT_FOUND")
        for bad in ({"limit": 1048577}, {"tail": 0}, {"offset": -1}, {"stream": "x"}):
            error(client.get(url, params=bad), 422, "VALIDATION_ERROR")
