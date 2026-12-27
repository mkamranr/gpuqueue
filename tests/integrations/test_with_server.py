"""``gpuqueue with-server``, with real processes."""

import os
import socket
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from gpuqueue.integrations import server as module
from gpuqueue.integrations.gpu import MemoryShare
from gpuqueue.integrations.server import IntegrationError, free_port, run_with_server

SERVER = """
import http.server, os, pathlib, sys, time
pathlib.Path("server.pid").write_text(str(os.getpid()))
pathlib.Path("arguments").write_text(" ".join(sys.argv[1:]))
start = time.monotonic()
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_GET(self):
        if self.path == "/die": os._exit(9)
        self.send_response(200 if time.monotonic() - start > 0.5 else 503)
        self.end_headers()
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""
CLIENT = """
import os, sys, urllib.request
assert os.environ["GPUQUEUE_SERVER_URL"] == sys.argv[1]
print(urllib.request.urlopen(sys.argv[1] + "/health").status)
sys.exit(int(sys.argv[2]))
"""


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def run(cwd: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "gpuqueue", "with-server", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("code", [0, 7])
def test_client_runs_against_a_ready_server(tmp_path: Path, code: int) -> None:
    python = sys.executable
    result = run(
        tmp_path,
        *("--", python, "-c", SERVER, "{port}"),
        *("--", python, "-c", CLIENT, "{url}", str(code)),
    )
    assert (result.returncode, result.stdout) == (code, "200\n"), result.stderr
    assert gone(int((tmp_path / "server.pid").read_text()))


@pytest.mark.parametrize(
    ("server", "client", "message"),
    [
        ("import sys; sys.exit(4)", "", "The server ended with exit code 4"),
        ("import time; time.sleep(60)", "", "did not answer within 1 seconds"),
        (
            SERVER,
            "import sys, time, urllib.request\n"
            "try: urllib.request.urlopen(sys.argv[1] + '/die')\n"
            "except OSError: time.sleep(60)",
            "The server ended with exit code 9",
        ),
    ],
)
def test_a_failing_server_ends_the_job(
    tmp_path: Path, server: str, client: str, message: str
) -> None:
    started = time.monotonic()
    result = run(
        tmp_path,
        *("--ready-timeout", "1" if "sleep" in server else "30"),
        *("--", sys.executable, "-c", server, "{port}"),
        *("--", sys.executable, "-c", client, "{url}"),
    )
    assert result.returncode == 1
    assert message in result.stderr
    assert time.monotonic() - started < 20


@pytest.mark.parametrize(
    "arguments",
    [[], ["--", "server", "{port}"], ["--", "server", "--", "client"], ["--", "--", "client"]],
)
def test_wrong_usage(tmp_path: Path, arguments: list[str]) -> None:
    assert run(tmp_path, *arguments).returncode == 2


def test_share_of_the_gpu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    server = [sys.executable, "-c", SERVER, "{port}", "--fraction={gpu_fraction}"]

    def start() -> int:
        return run_with_server(server, ["true"], ready_path="/", timeout=20)

    monkeypatch.setattr(module, "read_memory_share", lambda: None)
    with pytest.raises(IntegrationError, match="only known in a job"):
        start()
    monkeypatch.setattr(module, "read_memory_share", lambda: MemoryShare(16384, 24576, 24000))
    assert start() == 0
    assert (tmp_path / "arguments").read_text().endswith(" --fraction=0.666")


def test_port_is_not_one_that_the_system_hands_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """Otherwise another program can be given it before the server has bound it."""
    assert all(20000 <= free_port() < 32768 for _ in range(50))
    with closing(socket.create_server(("127.0.0.1", 0))) as taken:
        port = taken.getsockname()[1]
        monkeypatch.setattr("random.sample", lambda *_: [port, 20001])
        assert free_port() == 20001


def test_missing_program(tmp_path: Path) -> None:
    result = run(tmp_path, "--", "no-such-program", "{port}", "--", "true")
    assert result.returncode == 1
    assert "Cannot run 'no-such-program': No such file or directory." in result.stderr
