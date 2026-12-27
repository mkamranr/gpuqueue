import hashlib
import hmac
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from gpuqueue.notifications import Notification, UndeliverableError
from gpuqueue.notifications.webhook import WebhookNotifier

URL = "https://hooks.example/T0/hunter2"
NOTIFICATION = Notification(
    id="e1",
    event="job.failed",
    created_at=datetime(2026, 1, 1, tzinfo=UTC),
    job_id="j1",
    job_name="video",
    job_status="FAILED",
    group=None,
    submitted_by="alice",
    attempt_number=2,
    error_message="Exit code 1.",
    details={"exit_code": 1},
)


class Receiver:
    def __init__(self, status: int = 204) -> None:
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, headers={"Location": "https://elsewhere.example/"})


def create(receiver: Any, **options: Any) -> WebhookNotifier:
    return WebhookNotifier(
        {"url": URL, **options}, transport=httpx.MockTransport(receiver), clock=lambda: 1000.9
    )


def test_request(tmp_path: Path) -> None:
    receiver = Receiver()
    create(receiver).notify(NOTIFICATION)
    (request,) = receiver.requests
    assert (request.method, str(request.url)) == ("POST", URL)
    assert request.headers["Content-Type"] == "application/json"
    assert "X-GPUQueue-Signature" not in request.headers
    assert json.loads(request.content) == {
        "id": "e1",
        "event": "job.failed",
        "created_at": "2026-01-01T00:00:00+00:00",
        "summary": "GPUQueue job 'video' (j1): failed. Exit code 1.",
        "job": {
            "id": "j1",
            "name": "video",
            "status": "FAILED",
            "group": None,
            "submitted_by": "alice",
        },
        "attempt": 2,
        "error_message": "Exit code 1.",
        "details": {"exit_code": 1},
    }


def test_signature(tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("hush\n")
    receiver = Receiver()
    create(receiver, secret_file=str(secret)).notify(NOTIFICATION)
    (request,) = receiver.requests
    assert request.headers["X-GPUQueue-Timestamp"] == "1000"
    signed = hmac.new(b"hush", b"1000." + request.content, hashlib.sha256).hexdigest()
    assert request.headers["X-GPUQueue-Signature"] == f"sha256={signed}"


@pytest.mark.parametrize("status", [408, 425, 429, 500, 503])
def test_passing_trouble(status: int) -> None:
    with pytest.raises(ConnectionError, match=str(status)):
        create(Receiver(status)).notify(NOTIFICATION)


@pytest.mark.parametrize("status", [302, 400, 401, 404, 410])
def test_lasting_trouble(status: int) -> None:
    receiver = Receiver(status)
    with pytest.raises(UndeliverableError, match=str(status)):
        create(receiver).notify(NOTIFICATION)
    assert len(receiver.requests) == 1  # The redirect was not followed.


def test_messages_do_not_contain_the_address() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    with pytest.raises(ConnectionError) as failure:
        create(refuse).notify(NOTIFICATION)
    assert "hunter2" not in str(failure.value)
    assert failure.value.__cause__ is None
    with pytest.raises(ValueError, match="must start with https") as invalid:
        WebhookNotifier({"url": "ftp://x/hunter2"})
    assert "hunter2" not in str(invalid.value)


def test_address_from_a_file(tmp_path: Path) -> None:
    file = tmp_path / "url"
    file.write_text(URL + "\n")
    receiver = Receiver()
    notifier = WebhookNotifier({"url_file": str(file)}, transport=httpx.MockTransport(receiver))
    notifier.notify(NOTIFICATION)
    assert str(receiver.requests[0].url) == URL


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({}, "either url or url_file"),
        ({"url": URL, "url_file": "/x"}, "either url or url_file"),
        ({"url_file": "/missing/file"}, "cannot read"),
        ({"url_file": "/dev/null"}, "is empty"),
        ({"url": URL, "secret_file": "/dev/null"}, "is empty"),
        ({"url": "hooks.example"}, "must start with"),
        ({"url": URL, "other": 1}, "other: "),
        ({"url": URL, "timeout_seconds": 0}, "timeout_seconds: "),
    ],
)
def test_options(options: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        WebhookNotifier(options)
