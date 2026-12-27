"""Helpers for API tests."""

from typing import Any

from fastapi.testclient import TestClient

JOBS = "/api/v1/jobs"
MINIMAL: dict[str, Any] = {"command": ["python", "a.py"], "resources": {"vram_gb": 1}}


def submit(client: TestClient, **changes: Any) -> str:
    response = client.post(JOBS, json=MINIMAL | changes)
    assert response.status_code == 202, response.text
    job_id: str = response.json()["id"]
    return job_id


def error(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert set(response.json()) == {"error"}
    body: dict[str, Any] = response.json()["error"]
    assert set(body) == {"code", "message", "details"}
    assert body["code"] == code
    return body
