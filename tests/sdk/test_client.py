"""The client against scripted HTTP answers."""

import json
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from gpuqueue import GPUQueue
from gpuqueue.sdk import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError,
    ConflictError,
    GPUQueueClientError,
    InvalidRequestError,
    InvalidResponseError,
    JobStatus,
    NotFoundError,
    PermissionDeniedError,
    ServerError,
    WaitTimeoutError,
    client,
)

TIME = "2026-01-01T12:00:00Z"
RECEIPT = {"id": "j1", "status": "QUEUED", "created_at": TIME}
JOB: dict[str, Any] = {
    **RECEIPT,
    "name": None,
    "priority": "normal",
    "progress_percent": 50.0,
    "progress_message": "Half",
    "progress_updated_at": TIME,
    "error_message": None,
    "updated_at": TIME,
    "started_at": None,
    "finished_at": None,
    "command": ["x"],
    "working_dir": None,
    "resources": {
        "gpu": "auto",
        "vram_gb": 1,
        "cpu_cores": None,
        "system_ram_gb": None,
        "exclusive": False,
    },
    "execution": {"timeout_seconds": 1, "retries": 0, "termination_grace_seconds": 1},
    "environment_variables": [],
    "metadata": {},
    "result": None,
    "latest_attempt": None,
}

type Answer = httpx.Response | Exception


class FakeTime:
    """Time that passes only while the client sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class Server:
    """Gives scripted answers, repeating the last one, and records the requests."""

    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        # Responses remember their request, so a repeated one must be a copy.
        return httpx.Response(answer.status_code, content=answer.content)

    def connect(self, **options: Any) -> GPUQueue:
        return GPUQueue(transport=httpx.MockTransport(self.handle), **options)


def ok(body: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


def failure(status: int, code: str = "X", **details: Any) -> httpx.Response:
    return ok({"error": {"code": code, "message": "Message.", "details": details}}, status)


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
def fake_time(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    fake = FakeTime()
    monkeypatch.setattr(client, "time", fake)
    return fake


class TestRequests:
    def test_submit(self, server: Server) -> None:
        server.answers = [ok(RECEIPT, 202)]
        job = server.connect().submit(
            command=["python", Path("generate.py")],
            name="video-generation",
            gpu=[0, "GPU-b"],
            vram_gb=12,
            working_dir=Path("/work"),
            retries=1,
            timeout_seconds=60,
            environment={"A": "b"},
            idempotency_key="key",
        )
        assert (job.id, job.status) == ("j1", JobStatus.QUEUED)
        (request,) = server.requests
        assert (request.method, request.url.path) == ("POST", "/api/v1/jobs")
        assert request.headers["Idempotency-Key"] == "key"
        assert json.loads(request.content) == {
            "command": ["python", "generate.py"],
            "name": "video-generation",
            "working_dir": "/work",
            "resources": {"gpu": [0, "GPU-b"], "vram_gb": 12, "exclusive": False},
            "priority": "normal",
            "execution": {"timeout_seconds": 60, "retries": 1},
            "environment": {"A": "b"},
            "metadata": {},
        }

    def test_command_string_is_refused(self, server: Server) -> None:
        with pytest.raises(TypeError, match="list of arguments"):
            server.connect().submit("python a.py")
        assert server.requests == []

    def test_retrieve(self, server: Server) -> None:
        server.answers = [ok(JOB | {"added_later": 1})]
        job = server.connect().get_job("j1")
        assert (job.progress_percent, job.progress_message) == (50, "Half")
        assert job.created_at == datetime(2026, 1, 1, 12, tzinfo=UTC)

    def test_list(self, server: Server) -> None:
        server.answers = [ok({"items": [], "pagination": {"total": 0, "limit": 5, "offset": 0}})]
        queue = server.connect()
        queue.list_jobs(
            status=[JobStatus.QUEUED, "WAITING"],
            created_after=datetime(2026, 1, 1, tzinfo=UTC),
            limit=5,
        )
        queue.list_jobs(status="RUNNING", priority="high")
        first, second = (request.url.params for request in server.requests)
        assert first.multi_items() == [
            ("status", "QUEUED"),
            ("status", "WAITING"),
            ("created_after", "2026-01-01T00:00:00+00:00"),
            ("limit", "5"),
            ("offset", "0"),
        ]
        assert second.get_list("status") == ["RUNNING"]

    @pytest.mark.parametrize("action", ["cancel", "retry"])
    def test_actions(self, server: Server, action: str) -> None:
        server.answers = [ok(RECEIPT, 202)]
        assert getattr(server.connect(), action)("j1").id == "j1"
        (request,) = server.requests
        assert (request.method, request.url.path) == ("POST", f"/api/v1/jobs/j1/{action}")

    def test_logs(self, server: Server) -> None:
        chunk = {"attempt": 1, "stream": "stderr", "text": "x"}
        server.answers = [ok(chunk | {"offset": 0, "next_offset": 1, "end_offset": 1})]
        logs = server.connect().get_logs("j1", stream="stderr", tail=5)
        assert (logs.text, logs.next_offset) == ("x", 1)
        assert dict(server.requests[0].url.params) == {
            "stream": "stderr",
            "tail": "5",
            "offset": "0",
        }

    def test_ids_cannot_change_the_address(self, server: Server) -> None:
        server.answers = [failure(404)]
        queue = server.connect()
        with pytest.raises(NotFoundError):
            queue.get_job("../gpus?x=1")
        assert server.requests[0].url.raw_path == b"/api/v1/jobs/..%2Fgpus%3Fx%3D1"
        for bad in ("", ".", ".."):
            with pytest.raises(ValueError, match="ID"):
                queue.cancel(bad)


class TestConnection:
    def test_authentication(self, server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
        server.answers = [ok({"version": "1", "api_version": "v1"})]
        server.connect().version()
        server.connect(api_key="given\n").version()
        monkeypatch.setenv("GPUQUEUE_API_KEY", "from-environment")
        monkeypatch.setenv("GPUQUEUE_ENDPOINT", "https://gpu.example/prefix/")
        queue = server.connect()
        queue.version()
        assert [request.headers.get("Authorization") for request in server.requests] == [
            None,
            "Bearer given",
            "Bearer from-environment",
        ]
        assert str(server.requests[-1].url) == "https://gpu.example/prefix/api/v1/version"
        assert "from-environment" not in repr(queue)
        with pytest.raises(ValueError, match="invalid characters") as caught:
            server.connect(api_key="secret\nkey")
        assert "secret" not in str(caught.value)

    @pytest.mark.parametrize(
        "endpoint", ["127.0.0.1:8765", "ftp://host", "http://", "http://u:p@host", "http://h/?a=b"]
    )
    def test_invalid_endpoints(self, endpoint: str) -> None:
        with pytest.raises(ValueError, match="endpoint"):
            GPUQueue(endpoint)

    @pytest.mark.parametrize(
        ("endpoint", "proxied"),
        [
            ("http://127.0.0.1:8765", False),
            ("http://localhost:8765", False),
            ("http://[::1]:8765", False),
            ("http://gpu.example", True),
        ],
    )
    def test_key_for_a_local_daemon_never_goes_through_a_proxy(
        self, monkeypatch: pytest.MonkeyPatch, endpoint: str, proxied: bool
    ) -> None:
        for name in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:3128")
        with GPUQueue(endpoint) as queue:
            transport = queue._http._transport_for_url(httpx.URL(endpoint))
            assert (transport is not queue._http._transport) is proxied

    def test_closing(self, server: Server) -> None:
        with server.connect() as queue:
            pass
        with pytest.raises(RuntimeError, match="closed"):
            queue.version()

    def test_import_does_not_load_the_server(self) -> None:
        code = (
            "import sys, gpuqueue\n"
            "print(sorted(n for n in sys.modules if n.startswith('gpuqueue.')"
            " and not n.startswith('gpuqueue.sdk')), "
            "[n for n in ('fastapi', 'sqlalchemy', 'pynvml') if n in sys.modules])"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        assert result.stdout == "[] []\n"


class TestErrors:
    @pytest.mark.parametrize(
        ("status", "kind"),
        [
            (400, InvalidRequestError),
            (401, AuthenticationError),
            (403, PermissionDeniedError),
            (404, NotFoundError),
            (409, ConflictError),
            (422, InvalidRequestError),
            (500, ServerError),
        ],
    )
    def test_conversion(self, server: Server, status: int, kind: type[APIError]) -> None:
        server.answers = [failure(status, "SOME_CODE", key="value")]
        with pytest.raises(APIError) as caught:
            server.connect().get_job("j1")
        assert type(caught.value) is kind
        assert (caught.value.status_code, caught.value.code) == (status, "SOME_CODE")
        assert caught.value.details == {"key": "value"}
        assert str(caught.value) == "Message. [SOME_CODE]"
        assert len(server.requests) == 1

    def test_validation_errors_say_what_is_wrong(self, server: Server) -> None:
        problems = [{"field": "body.name", "message": "too long"}]
        server.answers = [failure(422, "VALIDATION_ERROR", problems=problems)]
        with pytest.raises(InvalidRequestError, match=r"body\.name: too long"):
            server.connect().submit(["x"])

    @pytest.mark.parametrize("body", [b"<html>", b"[]", b'{"error": "x"}', b""])
    def test_errors_from_something_else(self, server: Server, body: bytes) -> None:
        server.answers = [httpx.Response(418, content=body)]
        with pytest.raises(APIError) as caught:
            server.connect().get_job("j1")
        assert caught.value.code == "HTTP_418"

    @pytest.mark.parametrize("body", [b"<html>secret", b'{"id": "secret"}'])
    def test_unexpected_success(self, server: Server, body: bytes) -> None:
        server.answers = [httpx.Response(200, content=body)]
        with pytest.raises(InvalidResponseError) as caught:
            server.connect().get_job("j1")
        assert "secret" not in str(caught.value)

    def test_redirects_are_not_followed(self, server: Server) -> None:
        server.answers = [httpx.Response(307, headers={"Location": "http://other.example"})]
        with pytest.raises(APIError):
            server.connect(api_key="k").get_job("j1")
        assert len(server.requests) == 1


class TestRetries:
    def test_reads_are_repeated(self, server: Server, fake_time: FakeTime) -> None:
        server.answers = [httpx.ConnectError("refused"), failure(503), ok(JOB)]
        assert server.connect().get_job("j1").id == "j1"
        assert fake_time.sleeps == [0.2, 0.4]

    @pytest.mark.parametrize(
        ("answer", "kind"),
        [
            (httpx.ConnectError("refused"), APIConnectionError),
            (httpx.ReadTimeout("slow"), APITimeoutError),
            (failure(502), ServerError),
        ],
    )
    def test_reads_eventually_give_up(
        self, server: Server, fake_time: FakeTime, answer: Answer, kind: type[Exception]
    ) -> None:
        server.answers = [answer]
        with pytest.raises(kind):
            server.connect().get_job("j1")
        assert len(server.requests) == 3
        with pytest.raises(kind):
            server.connect(read_retries=0).get_job("j1")
        assert len(server.requests) == 4

    @pytest.mark.parametrize(
        "action",
        [
            lambda queue: queue.submit(["x"], idempotency_key="k"),
            lambda queue: queue.cancel("j1"),
            lambda queue: queue.retry("j1"),
            lambda queue: queue.disable_gpu("GPU-a"),
        ],
    )
    def test_changes_are_never_repeated(
        self, server: Server, fake_time: FakeTime, action: Callable[[GPUQueue], object]
    ) -> None:
        for answer in (httpx.ReadTimeout("slow"), failure(503)):
            server.requests.clear()
            server.answers = [answer]
            with pytest.raises(GPUQueueClientError):
                action(server.connect())
            assert len(server.requests) == 1

    def test_bad_health_is_an_answer(self, server: Server) -> None:
        component = {"status": "error", "detail": "x"}
        body = {
            "status": "error",
            "version": "1",
            "components": {"database": component, "gpu_backend": component},
        }
        server.answers = [ok(body, 503)]
        assert server.connect().health().components.database.detail == "x"
        assert len(server.requests) == 1


class TestWait:
    @staticmethod
    def job(status: str) -> httpx.Response:
        return ok(JOB | {"status": status})

    @pytest.mark.parametrize(
        "final", ["COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT", "INTERRUPTED"]
    )
    def test_until_over(self, server: Server, fake_time: FakeTime, final: str) -> None:
        server.answers = [
            self.job(status) for status in ("QUEUED", "RUNNING", "CANCELLING", "RETRY_WAIT", final)
        ]
        assert server.connect().wait("j1", timeout=3600, poll_interval=2).status == final
        assert fake_time.sleeps == [2, 2, 2, 2]

    def test_timeout(self, server: Server, fake_time: FakeTime) -> None:
        server.answers = [self.job("RUNNING")]
        with pytest.raises(WaitTimeoutError, match="RUNNING") as caught:
            server.connect().wait("j1", timeout=5, poll_interval=2)
        assert isinstance(caught.value, TimeoutError)
        assert caught.value.job is not None
        assert fake_time.sleeps == [2, 2, 1]
        assert {request.method for request in server.requests} == {"GET"}  # Not cancelled.

    def test_zero_timeout_checks_once(self, server: Server, fake_time: FakeTime) -> None:
        server.answers = [self.job("COMPLETED")]
        assert server.connect().wait("j1", timeout=0).status == "COMPLETED"

    def test_unresponsive_daemon_cannot_extend_the_wait(
        self, server: Server, fake_time: FakeTime
    ) -> None:
        def hang(request: httpx.Request) -> httpx.Response:
            fake_time.now += request.extensions["timeout"]["read"]
            raise httpx.ReadTimeout("slow")

        queue = GPUQueue(transport=httpx.MockTransport(hang))
        with pytest.raises(WaitTimeoutError):
            queue.wait("j1", timeout=10)
        assert fake_time.now <= 10.1

    def test_lost_daemon_ends_the_wait(self, server: Server, fake_time: FakeTime) -> None:
        server.answers = [self.job("RUNNING"), httpx.ConnectError("refused")]
        with pytest.raises(APIConnectionError):
            server.connect().wait("j1")

    def test_invalid_arguments(self, server: Server) -> None:
        with pytest.raises(ValueError, match="poll_interval"):
            server.connect().wait("j1", poll_interval=0)
        with pytest.raises(ValueError, match="timeout"):
            server.connect().wait("j1", timeout=-1)
