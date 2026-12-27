"""Helpers that run inside jobs."""

import http.server
import json
import sys
import threading
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.integrations import gpu, job


@pytest.fixture(autouse=True)
def reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job, "_last_sent", -1000.0)
    monkeypatch.setattr(job, "_warned", False)


@pytest.fixture
def received(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, Any]]]:
    found: list[tuple[str, Any]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None: ...

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            found.append((self.headers["Authorization"], json.loads(body)))
            self.send_response(204)
            self.end_headers()

    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        monkeypatch.setenv("GPUQUEUE_PROGRESS_URL", f"http://127.0.0.1:{server.server_port}/p")
        monkeypatch.setenv("GPUQUEUE_PROGRESS_TOKEN", "t")
        # Must not be used, even where nothing exempts this machine.
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        yield found
        server.shutdown()
        thread.join()


def test_reports_are_sent_at_most_once_a_second(received: list[Any]) -> None:
    assert list(job.track(range(50), name="Epoch")) == list(range(50))
    first = {"progress_percent": 2, "progress_message": "Epoch 1 of 50"}
    last = {"progress_percent": 100, "progress_message": "Epoch 50 of 50"}
    assert received == [("Bearer t", first), ("Bearer t", last)]


def test_values_are_made_acceptable(received: list[Any]) -> None:
    job.report_progress(250, "x" * 9999)
    assert received[0][1] == {"progress_percent": 100, "progress_message": "x" * 500}


def test_nothing_happens_outside_a_job(capsys: pytest.CaptureFixture[str]) -> None:
    assert list(job.track(iter("ab"))) == ["a", "b"]
    job.report_progress(1)
    assert job.reserved_memory_mb() is None
    assert capsys.readouterr().out == ""


def test_an_unreachable_daemon_is_mentioned_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GPUQUEUE_PROGRESS_URL", "http://127.0.0.1:1/p")
    monkeypatch.setenv("GPUQUEUE_PROGRESS_TOKEN", "secret-token")
    job.report_progress(100)
    job.report_progress(100)
    output = capsys.readouterr().out
    assert output.count("Could not report progress") == 1
    assert "secret-token" not in output


class FakeCuda:
    def __init__(self, *, available: bool = True) -> None:
        self.available = available
        self.fraction: float | None = None

    def is_available(self) -> bool:
        return self.available

    def get_device_properties(self, device: int) -> SimpleNamespace:
        return SimpleNamespace(total_memory=24576 * 1024**2)

    def set_per_process_memory_fraction(self, fraction: float, device: int) -> None:
        self.fraction = fraction

    def max_memory_reserved(self, device: int) -> int:
        return 10 * 1024**3


def test_pytorch_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    cuda = FakeCuda()
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
    monkeypatch.delitem(sys.modules, "gpuqueue.integrations.pytorch", raising=False)
    from gpuqueue.integrations.pytorch import limit_memory, suggest_vram_gb

    assert limit_memory() is None
    assert cuda.fraction is None
    monkeypatch.setenv("GPUQUEUE_RESERVED_MEMORY_MB", "12800")
    assert limit_memory() == 12288
    assert cuda.fraction == 0.5
    assert suggest_vram_gb() == 11.5
    monkeypatch.setenv("GPUQUEUE_RESERVED_MEMORY_MB", "512")
    with pytest.raises(ValueError, match="only covers the overhead"):
        limit_memory()
    cuda.available = False
    assert limit_memory() is None
    assert suggest_vram_gb() is None


def test_memory_share(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = FakeHardwareProvider()
    provider.add_gpu("GPU-a", total_memory_mb=24576)
    monkeypatch.setattr(gpu, "create_provider", lambda config: provider)
    assert gpu.read_memory_share() is None
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-a")
    assert gpu.read_memory_share() is None
    monkeypatch.setenv("GPUQUEUE_RESERVED_MEMORY_MB", "6144")
    share = gpu.read_memory_share()
    assert share is not None
    assert (share.fraction, share.total_mb) == (0.25, 24576)
    assert share.leave_free_mb == share.free_mb - 6144
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-b")
    assert gpu.read_memory_share() is None
