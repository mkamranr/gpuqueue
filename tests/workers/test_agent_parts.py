"""The parts of a worker: its credentials, its connection, and sending output."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.config import DatabaseConfig, Settings, WorkerConfig
from gpuqueue.core import JobLifecycle, Outcome
from gpuqueue.database import Database
from gpuqueue.domain import JobSpec, JobStatus, LogStream
from gpuqueue.exceptions import ConfigurationError
from gpuqueue.execution import LogStore
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.workers.agent import LogShipper, WorkerAgent
from gpuqueue.workers.client import DaemonClient, DaemonRefusedError, DaemonUnreachableError
from gpuqueue.workers.credentials import (
    WorkerCredentials,
    check_endpoint,
    load_credentials,
    save_credentials,
)
from gpuqueue.workers.protocol import MAX_LOG_CHUNK_BYTES

KEY = "k" * 40


class TestCredentials:
    def test_they_are_private_and_complete(self, tmp_path: Path) -> None:
        path = tmp_path / "new" / "worker.json"
        credentials = WorkerCredentials("https://gpu.example.com", "gqw_secret")
        save_credentials(path, credentials)
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
        assert [item.name for item in path.parent.iterdir()] == ["worker.json"]
        assert load_credentials(WorkerConfig(credentials_file=path)) == credentials
        assert "secret" not in repr(credentials)

    def test_exposed_or_broken_files_are_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "worker.json"
        config = WorkerConfig(credentials_file=path)
        with pytest.raises(ConfigurationError, match="not a worker yet"):
            load_credentials(config)
        for content in ("", "[]", '{"token": "gqw_secret"}'):
            path.write_text(content)
            path.chmod(0o600)
            with pytest.raises(ConfigurationError, match="Cannot read") as error:
                load_credentials(config)
            assert "gqw_secret" not in str(error.value)
        path.chmod(0o640)
        with pytest.raises(ConfigurationError, match="accessible to other users"):
            load_credentials(config)

    @pytest.mark.parametrize(
        ("given", "used"),
        [
            ("https://gpu.example.com/", "https://gpu.example.com"),
            ("https://gpu.example.com/queue/", "https://gpu.example.com/queue"),
            ("http://127.0.0.1:8787", "http://127.0.0.1:8787"),
            ("http://localhost:8787", "http://localhost:8787"),
            ("http://[::1]:8787", "http://[::1]:8787"),
        ],
    )
    def test_accepted_addresses(self, given: str, used: str) -> None:
        assert check_endpoint(given, WorkerConfig()) == used

    @pytest.mark.parametrize(
        "address",
        [
            "gpu.example.com",
            "ftp://gpu.example.com",
            "https://",
            "https://user:pw@gpu.example.com",
            "https://gpu.example.com/?x=1",
            "http://10.0.0.5:8787",
            "http://localhost.example.com",
        ],
    )
    def test_refused_addresses(self, address: str) -> None:
        with pytest.raises(ConfigurationError):
            check_endpoint(address, WorkerConfig())

    def test_a_vpn_can_be_trusted(self) -> None:
        config = WorkerConfig(allow_plain_http=True)
        assert check_endpoint("http://10.0.0.5:8787", config) == "http://10.0.0.5:8787"


def connect(handler: Callable[[httpx.Request], httpx.Response]) -> DaemonClient:
    return DaemonClient(
        WorkerCredentials("https://gpu.example.com", "gqw_secret"),
        WorkerConfig(),
        transport=httpx.MockTransport(handler),
    )


class TestConnection:
    def test_answers_that_are_not_the_daemons(self) -> None:
        with (
            connect(lambda _: httpx.Response(502, text="<html>")) as client,
            pytest.raises(DaemonRefusedError, match="status 502"),
        ):
            client.identify()
        with (
            connect(lambda _: httpx.Response(200, text="<html>")) as client,
            pytest.raises(DaemonRefusedError, match="not answer like a GPUQueue daemon"),
        ):
            client.identify()

    def test_the_token_is_not_taken_elsewhere(self) -> None:
        asked: list[str] = []

        def redirect(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.host)
            return httpx.Response(307, headers={"Location": "https://evil.example"})

        with connect(redirect) as client, pytest.raises(DaemonRefusedError):
            client.identify()
        assert asked == ["gpu.example.com"]

    def test_unreachable(self) -> None:
        def refuse(_: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        with connect(refuse) as client, pytest.raises(DaemonUnreachableError, match="refused"):
            client.identify()

    def test_unusable_certificates(self, tmp_path: Path) -> None:
        config = WorkerConfig(ca_file=tmp_path / "missing.pem")
        with pytest.raises(ConfigurationError, match=r"worker\.ca_file"):
            DaemonClient(WorkerCredentials("https://gpu.example.com", "x"), config)


def test_keys_and_tokens_open_different_doors(components: Components) -> None:
    client = TestClient(create_app(components, api_key=KEY))
    _, token = components.workers.add("box")

    def get(path: str, credential: str) -> int:
        headers = {"Authorization": f"Bearer {credential}"}
        return client.get(f"/api/v1{path}", headers=headers).status_code

    assert (get("/worker", token), get("/worker", KEY)) == (200, 401)
    assert (get("/jobs", token), get("/jobs", KEY)) == (401, 200)


def test_workers_need_a_token_even_if_nobody_else_does(components: Components) -> None:
    client = TestClient(create_app(components, api_key=None), base_url="http://localhost")
    assert client.get("/api/v1/jobs").status_code == 200
    assert client.get("/api/v1/worker").status_code == 401


def test_output_has_a_size_limit(components: Components) -> None:
    client = TestClient(create_app(components, api_key=KEY))
    _, token = components.workers.add("box")
    response = client.post(
        "/api/v1/worker/attempts/x/logs/stdout?offset=0",
        content=b"x" * (MAX_LOG_CHUNK_BYTES + 1),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 413


class TestAppending:
    def test_repeats_and_overlaps_are_harmless(self, tmp_path: Path) -> None:
        store = LogStore(tmp_path, max_bytes=1000)
        assert store.append("j/1/stdout", offset=0, data=b"") == 0
        assert store.append("j/1/stdout", offset=0, data=b"abc") == 3
        assert store.append("j/1/stdout", offset=0, data=b"abc") == 3
        assert store.append("j/1/stdout", offset=1, data=b"bcde") == 5
        assert store.append("j/1/stdout", offset=0, data=b"a") == 5
        assert store.read_bytes("j/1/stdout", offset=0, limit=99)[1] == b"abcde"

    def test_a_gap_drops_what_came_before(self, tmp_path: Path) -> None:
        store = LogStore(tmp_path, max_bytes=1000)
        store.append("j/1/stdout", offset=0, data=b"abc")
        assert store.append("j/1/stdout", offset=10, data=b"xyz") == 13
        offset, data, _ = store.read_bytes("j/1/stdout", offset=0, limit=99)
        assert (offset, data) == (10, b"xyz")

    def test_only_the_end_is_kept(self, tmp_path: Path) -> None:
        store = LogStore(tmp_path, max_bytes=100)
        for start in range(0, 1000, 70):
            store.append("j/1/stdout", offset=start, data=bytes([start // 70]) * 70)
        assert sum(path.stat().st_size for path in tmp_path.rglob("*.log")) <= 100
        offset, data, end = store.read_bytes("j/1/stdout", offset=0, limit=9999)
        assert end == offset + len(data) == 1050
        assert data.endswith(bytes([14]) * 70)


class Shipping:
    """A worker's database with one attempt that has ended, and a scripted daemon."""

    def __init__(self, tmp_path: Path, clock: Any) -> None:
        self.database = Database(DatabaseConfig(url=f"sqlite:///{tmp_path}/worker.db"))
        self.database.migrate()
        self.logs = LogStore(tmp_path / "logs", max_bytes=10_000_000)
        self.received = b""
        self.refuse_with: int | None = None
        with self.database.write() as uow:
            now = clock.utc()
            uow.gpus.upsert(uuid="G", current_index=0, name="T", total_memory_mb=9, now=now)
            lifecycle = JobLifecycle(uow, now=now)
            job = lifecycle.submit(JobSpec(command=("x",), resources={"vram_gb": 0.001}))
            _, attempt = lifecycle.schedule(job.id, expected=JobStatus.QUEUED, gpu_uuids=["G"])
            uow.logs.create(attempt.id, LogStream.STDOUT, file_path="out", now=now)
            self.job_id, self.attempt_id = job.id, attempt.id
        self.complete = 0
        self.shipper = LogShipper(
            self.database,
            self.logs,
            connect(self.answer),
            on_complete=self.count,
            monotonic=clock.monotonic,
        )

    def count(self) -> None:
        self.complete += 1

    def answer(self, request: httpx.Request) -> httpx.Response:
        if self.refuse_with is not None:
            return httpx.Response(self.refuse_with, json={"error": {"code": "X", "message": "no"}})
        offset = int(request.url.params["offset"])
        assert len(request.content) <= MAX_LOG_CHUNK_BYTES
        if request.content:
            assert offset <= len(self.received)
            self.received = self.received[:offset] + request.content
        return httpx.Response(200, content=json.dumps({"next_offset": len(self.received)}))

    def end(self, now: Any) -> None:
        with self.database.write() as uow:
            JobLifecycle(uow, now=now).conclude(
                self.job_id, target=JobStatus.FAILED, outcome=Outcome(), retry_delay=None
            )


@pytest.fixture
def shipping(tmp_path: Path, clock: Any) -> Iterator[Shipping]:
    shipping = Shipping(tmp_path, clock)
    yield shipping
    shipping.database.dispose()


def test_shipping_continues_where_the_daemon_stopped(shipping: Shipping, clock: Any) -> None:
    text = b"x" * (MAX_LOG_CHUNK_BYTES + 5)
    shipping.received = b"x" * 3  # From before this worker was restarted.
    shipping.logs.append("out", offset=0, data=text)
    shipping.shipper.ship_once()
    assert shipping.received == text
    assert not shipping.shipper.is_complete(shipping.attempt_id)
    shipping.logs.append("out", offset=len(text), data=b"end")
    shipping.end(clock.utc())
    shipping.shipper.ship_once()
    assert shipping.received == text + b"end"
    assert shipping.shipper.is_complete(shipping.attempt_id)
    shipping.shipper.ship_once()
    assert shipping.complete == 1


def test_an_end_is_not_held_back_forever(shipping: Shipping, clock: Any) -> None:
    shipping.end(clock.utc())
    shipping.refuse_with = 500  # Its disk is full, for example.
    shipping.shipper.ship_once()
    clock.advance(59)
    shipping.shipper.ship_once()
    assert not shipping.shipper.is_complete(shipping.attempt_id)
    clock.advance(2)
    shipping.shipper.ship_once()
    assert shipping.shipper.is_complete(shipping.attempt_id)


def test_unwanted_output_is_given_up_at_once(shipping: Shipping, clock: Any) -> None:
    shipping.end(clock.utc())
    shipping.refuse_with = 404
    shipping.shipper.ship_once()
    assert shipping.shipper.is_complete(shipping.attempt_id)


def test_an_end_is_reported_after_all_output(shipping: Shipping, clock: Any) -> None:
    """The daemon takes no more output of an attempt that is over."""
    reports: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sync"):
            reports.append(json.loads(request.content))
            return httpx.Response(200, json={})
        return shipping.answer(request)

    agent = WorkerAgent(
        Settings(),
        shipping.database,
        connect(answer),
        provider=FakeHardwareProvider(),
        logs=shipping.logs,
        machine_id="m",
    )
    shipping.logs.append("out", offset=0, data=b"last words")
    shipping.end(clock.utc())
    agent.sync_once()
    assert "ended" not in reports[-1]["attempts"][0]
    agent._shipper.ship_once()
    assert shipping.received == b"last words"
    agent.sync_once()
    assert reports[-1]["attempts"][0]["ended"]["status"] == "FAILED"
