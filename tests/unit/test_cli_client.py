"""Client commands against scripted HTTP answers."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from gpuqueue.cli import support
from gpuqueue.cli.main import app
from gpuqueue.sdk import GPUQueue

TIME = "2026-01-01T12:00:00Z"
RECEIPT = {"id": "j1", "status": "QUEUED", "created_at": TIME}


class Daemon:
    """Answers through a function and records the requests."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer: Callable[[httpx.Request], httpx.Response] = lambda _: httpx.Response(
            202, json=RECEIPT
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.answer(request)

    @property
    def job(self) -> dict[str, Any]:
        """The job submitted by the only request."""
        (request,) = self.requests
        body: dict[str, Any] = json.loads(request.content)
        return body


@pytest.fixture
def daemon(monkeypatch: pytest.MonkeyPatch) -> Daemon:
    daemon = Daemon()

    def connect(endpoint: str, api_key: str | None) -> GPUQueue:
        transport = httpx.MockTransport(daemon.handle)
        return GPUQueue(endpoint, api_key, transport=transport, read_retries=0)

    monkeypatch.setattr(support, "GPUQueue", connect)
    return daemon


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def plain(text: str) -> str:
    """Remove terminal colours, which Typer forces on in CI (GITHUB_ACTIONS, FORCE_COLOR)."""
    return _ANSI.sub("", text)


def run(*arguments: str, stdin: str | None = None) -> Any:
    result = CliRunner().invoke(app, arguments, input=stdin)
    # Anything but a deliberate exit would be shown to the user as a traceback.
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result


class TestSubmit:
    def test_command(self, daemon: Daemon) -> None:
        result = run(
            *[
                "submit",
                "--name",
                "video",
                "--gpu",
                "auto",
                "--vram",
                "12",
                "--priority",
                "high",
                "--retries",
                "2",
            ],
            *["--env", "A=b=c", "--idempotency-key", "k", "--", "python", "a.py", "--name", "--"],
        )
        assert (result.exit_code, result.stdout) == (0, "j1\n")
        assert daemon.job == {
            "command": ["python", "a.py", "--name", "--"],
            "name": "video",
            "working_dir": str(Path.cwd()),
            "resources": {"gpu": "auto", "vram_gb": 12, "exclusive": False},
            "priority": "high",
            "execution": {"retries": 2},
            "environment": {"A": "b=c"},
            "metadata": {},
        }
        assert daemon.requests[0].headers["Idempotency-Key"] == "k"

    def test_file_with_overrides(self, daemon: Daemon, tmp_path: Path) -> None:
        file = tmp_path / "job.yaml"
        file.write_text(
            "command: [python, a.py]\nname: from-file\nresources: {vram_gb: 4, gpu: [0, 1]}\n"
            "environment: {A: a, B: b}\nmetadata: {x: 1}\nexecution:\n"
        )
        result = run("submit", str(file), "--vram", "8", "--env", "A=z", "--output", "json")
        assert json.loads(result.stdout) == RECEIPT
        job = daemon.job
        assert (job["name"], job["metadata"]) == ("from-file", {"x": 1})
        assert job["resources"] == {"gpu": [0, 1], "vram_gb": 8, "exclusive": False}
        assert job["environment"] == {"A": "z", "B": "b"}
        assert "working_dir" not in job

    def test_file_from_stdin(self, daemon: Daemon) -> None:
        assert run("submit", "-", stdin='{"command": ["x"]}').exit_code == 0
        assert daemon.job["command"] == ["x"]

    @pytest.mark.parametrize(
        ("text", "expected"),
        [("auto", "auto"), ("0", 0), ("GPU-a", "GPU-a"), ("0, GPU-a", [0, "GPU-a"])],
    )
    def test_gpu_selection(self, daemon: Daemon, text: str, expected: object) -> None:
        assert run("submit", "--gpu", text, "--", "x").exit_code == 0
        assert daemon.job["resources"]["gpu"] == expected

    def test_environment_can_be_passed_on(
        self, daemon: Daemon, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TOKEN", "value")
        assert run("submit", "--env", "TOKEN", "--", "x").exit_code == 0
        assert daemon.job["environment"] == {"TOKEN": "value"}

    def test_relative_working_dir(self, daemon: Daemon) -> None:
        run("submit", "--working-dir", "sub", "--", "x")
        assert daemon.job["working_dir"] == str(Path.cwd() / "sub")

    def test_quoted_command_gets_a_note(self, daemon: Daemon) -> None:
        result = run("submit", "--", "echo 'unbalanced")
        assert (result.exit_code, result.stdout) == (0, "j1\n")
        assert "No shell splits it" in result.stderr

    @pytest.mark.parametrize(
        ("arguments", "message"),
        [
            ([], "either a job file or a command"),
            (["job.yaml", "--", "x"], "either a job file or a command"),
            (["--"], "command:"),
            (["absent.yaml"], "absent.yaml"),
            (["--env", "NOT_SET", "--", "x"], "NOT_SET"),
            (["--priority", "urgent", "--", "x"], "priority"),
            (["--vram", "-1", "--", "x"], r"resources.vram_gb"),
            (["--idempotency-key", "a\nb", "--", "x"], "idempotency-key"),
        ],
    )
    def test_mistakes(self, daemon: Daemon, arguments: list[str], message: str) -> None:
        result = run("submit", *arguments)
        assert result.exit_code == 2
        assert message in plain(result.stderr)
        assert daemon.requests == []

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("- a", "mapping"),
            ("", "mapping"),
            ("a: [secret", "not valid YAML"),
            ("command: python a.py", "command"),
            ("command: [x]\nvram: 3", "vram"),
            ("command: [x]\nresources: secret", "resources"),
            ("command: [x]\nenvironment: {A: [secret]}", "environment.A"),
        ],
    )
    def test_bad_files(self, daemon: Daemon, text: str, message: str) -> None:
        result = run("submit", "--vram", "1", "-", stdin=text)
        assert result.exit_code == 2
        assert message in result.stderr
        assert "secret" not in result.stderr
        assert daemon.requests == []


class TestConnection:
    @pytest.fixture
    def key_file(self) -> Path:
        path = Path.home() / ".local/share/gpuqueue/api_key"
        path.parent.mkdir(parents=True)
        path.write_text("from-file\n")
        return path

    def test_configured_daemon_gets_the_key_from_its_file(
        self, daemon: Daemon, key_file: Path, tmp_path: Path
    ) -> None:
        config = tmp_path / "c.yaml"
        config.write_text("server: {port: 9000}")
        run("jobs", "cancel", "j1", "--config", str(config))
        (request,) = daemon.requests
        assert str(request.url) == "http://127.0.0.1:9000/api/v1/jobs/j1/cancel"
        assert request.headers["Authorization"] == "Bearer from-file"

    @pytest.mark.parametrize("by_option", [True, False])
    def test_key_file_is_not_used_for_other_addresses(
        self, daemon: Daemon, key_file: Path, monkeypatch: pytest.MonkeyPatch, by_option: bool
    ) -> None:
        if by_option:
            run("jobs", "cancel", "j1", "--endpoint", "http://other.example")
        else:
            monkeypatch.setenv("GPUQUEUE_ENDPOINT", "http://other.example")
            run("jobs", "cancel", "j1")
        assert daemon.requests[0].url.host == "other.example"
        assert "Authorization" not in daemon.requests[0].headers

    def test_environment_comes_first(
        self, daemon: Daemon, key_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GPUQUEUE_API_KEY", "from-environment")
        run("jobs", "cancel", "j1")
        assert daemon.requests[0].headers["Authorization"] == "Bearer from-environment"

    def test_bad_endpoint(self) -> None:
        result = run("status", "--endpoint", "nonsense")
        assert result.exit_code == 3
        assert "endpoint" in result.stderr


class TestExitCodes:
    @pytest.mark.parametrize(
        ("status", "expected"), [(400, 2), (422, 2), (401, 3), (404, 5), (409, 6), (500, 1)]
    )
    def test_refusals(self, daemon: Daemon, status: int, expected: int) -> None:
        body = {"error": {"code": "SOME_CODE", "message": "Message.", "details": {}}}
        daemon.answer = lambda _: httpx.Response(status, json=body)
        result = run("jobs", "retry", "j1")
        assert (result.exit_code, result.stdout) == (expected, "")
        assert "Error: Message. [SOME_CODE]" in result.stderr

    def test_unreachable(self, daemon: Daemon) -> None:
        def refuse(_: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        daemon.answer = refuse
        result = run("jobs", "list")
        assert result.exit_code == 4
        assert "gpuqueue serve" in result.stderr

    def test_unhealthy(self, daemon: Daemon) -> None:
        bad = {"status": "error", "detail": "broken"}
        body = {
            "status": "error",
            "version": "1",
            "components": {"database": bad, "gpu_backend": bad, "scheduler": bad},
        }
        daemon.answer = lambda _: httpx.Response(503, json=body)
        result = run("status")
        assert result.exit_code == 4
        assert "error: broken" in result.stdout
        assert json.loads(run("status", "-o", "json").stdout) == {"health": body, "metrics": None}

    @pytest.mark.parametrize("command", ["get", "cancel", "retry", "wait", "logs", "events"])
    def test_empty_id(self, daemon: Daemon, command: str) -> None:
        assert run("jobs", command, "").exit_code == 2
        assert daemon.requests == []


class TestLogs:
    @staticmethod
    def serve(daemon: Daemon, content: str, *, dropped: int = 0, chunk: int = 4) -> None:
        """Serve ``content``, of which the first ``dropped`` characters are gone."""

        def answer(request: httpx.Request) -> httpx.Response:
            params = request.url.params
            start = max(int(params["offset"]), dropped)
            if "tail" in params:
                start = len(content) - 2
            text = content[start : start + chunk]
            body = {"attempt": 1, "stream": params["stream"], "text": text, "offset": start}
            return httpx.Response(
                200, json=body | {"next_offset": start + len(text), "end_offset": len(content)}
            )

        daemon.answer = answer

    def test_everything_is_printed(self, daemon: Daemon) -> None:
        self.serve(daemon, "0123456789\n")
        result = run("jobs", "logs", "j1", "--stream", "stderr")
        assert (result.stdout, result.stderr) == ("0123456789\n", "")
        assert {request.url.params["stream"] for request in daemon.requests} == {"stderr"}

    def test_dropped_output_is_mentioned(self, daemon: Daemon) -> None:
        self.serve(daemon, "0123456789", dropped=3)
        result = run("jobs", "logs", "j1")
        assert result.stdout == "3456789"
        assert result.stderr.count("dropped") == 1

    def test_tail(self, daemon: Daemon) -> None:
        self.serve(daemon, "0123456789", dropped=3)
        result = run("jobs", "logs", "j1", "--tail", "1")
        assert (result.stdout, result.stderr) == ("89", "")


def test_text_cannot_control_the_terminal() -> None:
    assert support.cell("a\x1b[2J\nb\u202eé") == r"a\x1b[2J\nb\u202eé"


WORKER = {
    "name": "box",
    "status": "online",
    "enabled": True,
    "detail": None,
    "gpu_count": 2,
    "active_attempts": 1,
    "created_at": TIME,
    "last_seen_at": TIME,
    "gpu_driver_version": "580.1",
    "capabilities": {
        "version": "0.5.0",
        "hostname": "box.lan",
        "platform": "Linux",
        "python_version": "3.12",
        "cpu_count": 8,
        "memory_mb": 65536,
    },
}


class TestWorkers:
    def test_submit_to_a_worker(self, daemon: Daemon) -> None:
        run("submit", "--vram", "1", "--worker", "box", "--", "true")
        assert daemon.job["resources"]["worker"] == "box"
        daemon.requests.clear()
        # Daemons from before 0.5 do not know the field.
        run("submit", "--vram", "1", "--", "true")
        assert "worker" not in daemon.job["resources"]

    def test_the_token_is_alone_on_stdout(self, daemon: Daemon) -> None:
        daemon.answer = lambda _: httpx.Response(201, json={"worker": WORKER, "token": "gqw_x"})
        result = run("worker", "add", "box")
        assert result.stdout == "gqw_x\n"
        assert "shown only once" in result.stderr
        assert json.loads(daemon.requests[0].content) == {"name": "box"}

    def test_list_and_inspect(self, daemon: Daemon) -> None:
        daemon.answer = lambda _: httpx.Response(200, json={"items": [WORKER]})
        assert "box.lan" in run("worker", "list").stdout
        daemon.answer = lambda _: httpx.Response(200, json=WORKER | {"enabled": False})
        text = run("worker", "inspect", "box").stdout
        assert "online, disabled" in text
        assert "64 GB" in text

    def test_remove(self, daemon: Daemon) -> None:
        daemon.answer = lambda _: httpx.Response(204)
        assert run("worker", "remove", "box").exit_code == 0
        assert run("worker", "remove", "box", "--force").exit_code == 0
        assert [item.url.params["force"] for item in daemon.requests] == ["false", "true"]
        assert {item.method for item in daemon.requests} == {"DELETE"}

    def test_join_refuses_to_send_a_token_in_the_open(self) -> None:
        result = run("worker", "join", "http://10.0.0.5:8787", stdin="gqw_x\n")
        assert result.exit_code == 3
        assert "not encrypted" in result.stderr

    def test_run_needs_join_first(self) -> None:
        result = run("worker", "run")
        assert result.exit_code == 3
        assert "not a worker yet" in result.stderr
