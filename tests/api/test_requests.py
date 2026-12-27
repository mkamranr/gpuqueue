"""What surrounds every request."""

import io
import json
import logging
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.api.middleware import MAX_REQUEST_BYTES
from gpuqueue.config import LoggingConfig
from gpuqueue.logging import configure_logging, get_logger
from tests.api.support import JOBS, MINIMAL, error


@pytest.fixture
def app(components: Components) -> FastAPI:
    return create_app(components, api_key=None)


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)


@pytest.fixture
def log() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    stream = io.StringIO()
    configure_logging(LoggingConfig(), stream=stream)
    yield stream
    root.handlers[:] = handlers
    root.setLevel(level)


def test_request_id(app: FastAPI, client: TestClient, log: io.StringIO) -> None:
    @app.get("/boom")
    def boom() -> None:
        get_logger("test").info("test.before")
        raise RuntimeError("boom")

    ids = [client.get(JOBS).headers["X-Request-ID"] for _ in range(2)]
    assert len(set(ids)) == 2
    assert all(len(item) == 32 for item in ids)
    assert client.get(JOBS, headers={"X-Request-ID": "abc-1"}).headers["X-Request-ID"] == "abc-1"
    # Not repeated, because it would end up in the log.
    for bad in ("a b", "x" * 65, '"}', "\x1b[31m"):
        assert client.get(JOBS, headers={"X-Request-ID": bad}).headers["X-Request-ID"] != bad

    response = client.get("/boom", headers={"X-Request-ID": "failing"})
    error(response, 500, "INTERNAL_ERROR")
    assert response.headers["X-Request-ID"] == "failing"
    lines = [json.loads(line) for line in log.getvalue().splitlines()]
    assert [line["request_id"] for line in lines if line["event"] == "test.before"] == ["failing"]


def test_changes_are_logged_with_the_request_id(client: TestClient, log: io.StringIO) -> None:
    client.post(JOBS, json=MINIMAL, headers={"X-Request-ID": "abc"})
    lines = [json.loads(line) for line in log.getvalue().splitlines()]
    (changed,) = [line for line in lines if line["event"] == "access.changed"]
    assert (changed["request_id"], changed["actor"], changed["action"]) == (
        "abc",
        "anonymous",
        "job.submit",
    )


def test_large_requests_are_refused(client: TestClient) -> None:
    fits = b" " * (MAX_REQUEST_BYTES - len(json.dumps(MINIMAL))) + json.dumps(MINIMAL).encode()
    headers = {"Content-Type": "application/json"}
    assert client.post(JOBS, content=fits, headers=headers).status_code == 202
    response = client.post(JOBS, content=b" " + fits, headers=headers)
    error(response, 413, "REQUEST_TOO_LARGE")

    def parts() -> Iterator[bytes]:
        for _ in range(MAX_REQUEST_BYTES // 65536 + 1):
            yield b" " * 65536

    error(client.post(JOBS, content=parts(), headers=headers), 413, "REQUEST_TOO_LARGE")


def test_requests_are_counted_by_route(client: TestClient, components: Components) -> None:
    client.get(f"{JOBS}/a")
    client.get(f"{JOBS}/b")
    client.get("/made/up")
    client.request("WHATEVER", "/api/v1/jobs")
    requests = components.metrics.snapshot().requests
    assert requests["GET", "/api/v1/jobs/{job_id}", 404] == 2
    # Strangers must not be able to create new time series.
    assert requests["GET", "other", 404] == 1
    assert {method for method, _, _ in requests} == {"GET", "other"}
