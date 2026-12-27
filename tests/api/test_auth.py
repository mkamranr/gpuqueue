from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gpuqueue.api.app import create_app
from gpuqueue.api.auth import load_or_create_api_key
from gpuqueue.api.dependencies import Components
from gpuqueue.exceptions import ConfigurationError

KEY = "k" * 40
BODIES = {
    "/api/v1/jobs": {"command": ["x"]},
    "/api/v1/jobs/{job_id}/progress": {"progress_percent": 1},
    "/api/v1/keys": {"name": "x", "role": "viewer"},
}


@pytest.fixture
def app(components: Components) -> FastAPI:
    return create_app(components, api_key=KEY)


def test_every_operation_except_health_needs_the_key(app: FastAPI) -> None:
    """Driven by the OpenAPI document, so that a new route cannot be forgotten."""
    client = TestClient(app)
    checked = 0
    for path, operations in app.openapi()["paths"].items():
        for method in operations:
            if path == "/api/v1/health":
                continue
            for value in (b"", b"Bearer wrong", f"Basic {KEY}".encode(), b"Bearer \xff"):
                headers = {b"Authorization": value}
                url = path.format(
                    job_id="x", gpu_uuid="x", name="x", attempt_id="x", stream="stdout"
                )
                # A valid body, where one is needed, so that only the credential is wrong.
                body = BODIES.get(path)
                response = client.request(method, url, headers=headers, json=body)
                assert response.status_code == 401, (method, path)
                assert response.json()["error"]["code"] == "UNAUTHORIZED"
                assert response.headers["WWW-Authenticate"] == "Bearer"
            checked += 1
    assert checked == 39
    assert client.get("/api/v1/health").status_code == 200


def test_correct_key_is_accepted(app: FastAPI) -> None:
    client = TestClient(app, headers={"Authorization": f"Bearer {KEY}"})
    assert client.get("/api/v1/jobs").status_code == 200


def test_key_is_generated_once_and_private(tmp_path: Path) -> None:
    path = tmp_path / "new" / "api_key"
    key = load_or_create_api_key(path)
    assert len(key) >= 40
    assert load_or_create_api_key(path) == key
    assert path.stat().st_mode & 0o777 == 0o600
    assert [item.name for item in path.parent.iterdir()] == ["api_key"]
    assert load_or_create_api_key(tmp_path / "other") != key


def test_unsafe_keys_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "api_key"
    path.write_text(KEY)
    path.chmod(0o644)
    with pytest.raises(ConfigurationError, match="accessible to other users"):
        load_or_create_api_key(path)
    path.chmod(0o600)
    assert load_or_create_api_key(path) == KEY
    path.write_text("short")
    with pytest.raises(ConfigurationError, match="shorter"):
        load_or_create_api_key(path)


@pytest.mark.parametrize(
    ("headers", "accepted"),
    [
        ({}, True),
        ({"Host": "localhost:8765"}, True),
        ({"Host": "[::1]:8765"}, True),
        ({"Origin": "http://localhost:3000"}, True),
        ({"Host": "rebound.example"}, False),
        ({"Origin": "https://evil.example"}, False),
        ({"Origin": "null"}, False),
        ({"Origin": "http://[broken"}, False),
    ],
)
def test_web_pages_are_kept_out_when_there_is_no_key(
    components: Components, headers: dict[str, str], accepted: bool
) -> None:
    client = TestClient(create_app(components, api_key=None), base_url="http://127.0.0.1")
    body = {"command": ["x"], "resources": {"vram_gb": 1}}
    response = client.post("/api/v1/jobs", json=body, headers=headers)
    assert response.status_code == (202 if accepted else 401)
