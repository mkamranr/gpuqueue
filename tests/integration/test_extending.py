"""The real daemon, as it is started by users, with a plugin for its GPUs and with a webhook."""

import hashlib
import hmac
import json
import os
import queue
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from gpuqueue import GPUQueue
from gpuqueue.sdk import AuthenticationError, PermissionDeniedError
from tests.integration.support import Daemon, python
from tests.plugin_support import install_plugin
from tests.unit.test_plugins import BACKEND

ROOT = Path(__file__).parents[2]


class Receiver(HTTPServer):
    """Accepts events, or answers with status 503 while ``down`` is set."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.received: queue.Queue[tuple[dict[str, str], bytes]] = queue.Queue()
        self.down = False


class _Handler(BaseHTTPRequestHandler):
    server: Receiver

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        down = self.server.down
        self.server.received.put((dict(self.headers) | {"down": str(down)}, body))
        self.send_response(503 if down else 204)
        self.end_headers()

    def log_message(self, *_: object) -> None:
        """Stay quiet."""


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    server = Receiver()
    thread = threading.Thread(target=server.serve_forever, args=(0.02,))
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


class ServedDaemon(Daemon):
    """``gpuqueue serve`` with a configuration file."""

    def start(self, **extra: str) -> GPUQueue:
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-c", "from gpuqueue.cli.main import main; main()", "serve"],
                env=os.environ
                | {
                    "HOME": str(self.directory),  # Where jobs start.
                    "GPUQUEUE_CONFIG": str(self.directory / "config.yaml"),
                    "PYTHONPATH": f"{ROOT}{os.pathsep}{self.directory / 'site'}",
                    **extra,
                },
                stdout=log,
                stderr=log,
            )
        key = self.directory / "api_key"
        address = f"http://127.0.0.1:{self.port}"
        with GPUQueue(address, read_retries=6) as anonymous:
            anonymous.health()
        self.queue = GPUQueue(address, key.read_text())
        return self.queue


@pytest.fixture
def daemon(tmp_path: Path, receiver: Receiver) -> Iterator[ServedDaemon]:
    (tmp_path / "site").mkdir()
    install_plugin(tmp_path / "site", "test-backend", BACKEND, hardware="testgpu=Backend")
    (tmp_path / "secret").write_text("hush")
    daemon = ServedDaemon(tmp_path)
    configuration = {
        "server": {"port": daemon.port},
        "database": {"url": f"sqlite:///{tmp_path}/gpuqueue.db"},
        "security": {"api_key_file": str(tmp_path / "api_key")},
        "execution": {"log_directory": str(tmp_path / "logs")},
        "scheduler": {"interval_ms": 20},
        "gpu": {
            "backend": "testgpu",
            "options": {"count": 2},
            "telemetry_interval_seconds": 0.05,
            "safety_margin_gb": 0,
        },
        "notifications": {
            "hook": {
                "type": "webhook",
                "options": {
                    "url": f"http://127.0.0.1:{receiver.server_port}/x",
                    "secret_file": str(tmp_path / "secret"),
                },
            }
        },
    }
    (tmp_path / "config.yaml").write_text(json.dumps(configuration))
    yield daemon
    if daemon.process is not None:
        daemon.kill(signal.SIGTERM)


def next_event(receiver: Receiver) -> tuple[str, str]:
    """Return the job and event of the next request that was accepted, checking its signature."""
    while True:
        headers, body = receiver.received.get(timeout=30)
        signed = f"{headers['X-GPUQueue-Timestamp']}.".encode() + body
        expected = hmac.new(b"hush", signed, hashlib.sha256).hexdigest()
        assert headers["X-GPUQueue-Signature"] == f"sha256={expected}"
        if headers["down"] == "False":
            content = json.loads(body)
            return content["job"]["id"], content["event"]


def test_plugin_and_webhook(daemon: ServedDaemon, receiver: Receiver) -> None:
    client = daemon.start()
    assert [gpu.uuid for gpu in client.list_gpus()] in ([], ["GPU-T0", "GPU-T1"])
    code = (
        "import os; print(os.environ['TEST_VISIBLE_DEVICES'], 'CUDA_VISIBLE_DEVICES' in os.environ)"
    )
    good = client.submit(python(code), vram_gb=0.5, gpu="GPU-T1").id
    assert client.wait(good, timeout=30, poll_interval=0.05).status == "COMPLETED", client.get_job(
        good
    ).latest_attempt
    assert client.get_logs(good).text == "GPU-T1 False\n"
    assert next_event(receiver) == (good, "job.completed")

    # An event that could not be delivered survives the death of the daemon.
    receiver.down = True
    bad = client.submit(python("raise SystemExit(3)"), vram_gb=0.5).id
    assert client.wait(bad, timeout=30, poll_interval=0.05).status == "FAILED"
    headers, _ = receiver.received.get(timeout=30)
    assert headers["down"] == "True"
    daemon.kill()
    receiver.down = False
    daemon.start()
    assert next_event(receiver) == (bad, "job.failed")
    assert receiver.received.empty()
    assert "hush" not in daemon.log.read_text()


def test_keys_survive_a_restart(daemon: ServedDaemon) -> None:
    admin = daemon.start()
    address = admin.endpoint
    secret = admin.add_key("alice", "submitter").secret
    daemon.kill()
    admin = daemon.start()
    with GPUQueue(address, secret) as alice:
        assert alice.identity().role == "submitter"
        job_id = alice.submit(python("pass"), vram_gb=0.5).id
        assert alice.wait(job_id, timeout=30, poll_interval=0.05).submitted_by == "alice"
        with pytest.raises(PermissionDeniedError):
            alice.disable_gpu("GPU-T0")
        assert [key.name for key in admin.list_keys()] == ["alice"]
        assert {item.action for item in admin.audit(actor="alice").items} == {"job.submit"}
        renewed = admin.renew_key("alice", expires_in_days=1)
        assert renewed.key.expires_at is not None
        with pytest.raises(AuthenticationError):
            alice.identity()
    with GPUQueue(address, renewed.secret) as alice:
        alice.identity()
        admin.remove_key("alice")
        with pytest.raises(AuthenticationError):
            alice.identity()
    assert secret not in daemon.log.read_text()


def test_a_backend_that_cannot_select_gpus_fails_the_job(
    daemon: ServedDaemon, tmp_path: Path
) -> None:
    module = tmp_path / "site" / "test_backend.py"
    module.write_text(
        BACKEND.replace(
            'return {"TEST_VISIBLE_DEVICES": ",".join(gpu_uuids)}', "raise RuntimeError('no idea')"
        )
    )
    client = daemon.start()
    job_id = client.submit(python("pass"), vram_gb=0.5).id
    job = client.wait(job_id, timeout=30, poll_interval=0.05)
    assert job.status == "FAILED"
    assert "cannot select its GPUs: no idea" in (job.error_message or "")
    # It holds nothing any more.
    assert all(gpu.reservations.count == 0 for gpu in client.list_gpus())


def test_bad_plugin_configuration_is_explained(daemon: ServedDaemon, tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", "from gpuqueue.cli.main import main; main()", "serve"],
        env=os.environ
        | {
            "GPUQUEUE_CONFIG": str(tmp_path / "config.yaml"),
            "GPUQUEUE_GPU__BACKEND": "missing",
            "PYTHONPATH": str(ROOT),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 3
    assert "gpu.backend: there is no 'missing'. Available: none, nvidia." in result.stderr
    assert "Traceback" not in result.stderr
