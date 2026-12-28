"""Real workers in their own processes, and what happens when things break."""

import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gpuqueue import GPUQueue
from gpuqueue.config import Settings
from gpuqueue.daemon import build_app
from gpuqueue.database import Database
from gpuqueue.hardware import create_provider
from gpuqueue.sdk import ConflictError, JobStatus
from gpuqueue.sdk.models import Job
from tests.execution.bench import is_running
from tests.integration.support import Daemon, python, wait_running

SCRIPT = Path(__file__).with_name("worker_process.py")


def eventually[T](what: Callable[[], T], *, seconds: float = 25) -> T:
    """Repeat until the result is true."""
    deadline = time.monotonic() + seconds
    while not (result := what()):
        assert time.monotonic() < deadline, "it never happened"
        time.sleep(0.05)
    return result


class Wire:
    """Forwards connections to the daemon, and can be cut."""

    def __init__(self, target: int, tls: ssl.SSLContext | None = None) -> None:
        self._target = target
        self._tls = tls
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.is_cut = False
        self._open: set[socket.socket] = set()
        threading.Thread(target=self._accept, daemon=True).start()

    def cut(self) -> None:
        self.is_cut = True
        for connection in list(self._open):
            with suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)

    def mend(self) -> None:
        self.is_cut = False

    def close(self) -> None:
        self.cut()
        self._listener.close()

    def _accept(self) -> None:
        with suppress(OSError):
            while True:
                near, _ = self._listener.accept()
                if self.is_cut:
                    near.close()
                    continue
                if self._tls is not None:
                    try:
                        near = self._tls.wrap_socket(near, server_side=True)
                    except OSError:
                        continue  # The other side does not trust it.
                try:
                    far = socket.create_connection(("127.0.0.1", self._target))
                except OSError:
                    near.close()  # The daemon is not running.
                    continue
                self._open |= {near, far}
                for source, sink in ((near, far), (far, near)):
                    threading.Thread(target=self._copy, args=(source, sink), daemon=True).start()

    def _copy(self, source: socket.socket, sink: socket.socket) -> None:
        with suppress(OSError):
            while data := source.recv(65536):
                sink.sendall(data)
        for connection in (source, sink):
            with suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)


class RemoteMachine:
    """A worker with its own data, which joins with the real command."""

    def __init__(self, directory: Path, name: str, port: int, *, gpus: str = "GPU-b") -> None:
        directory.mkdir(exist_ok=True)
        self.name = name
        self.directory = directory
        self.log = directory / "worker.log"
        self.process: subprocess.Popen[bytes] | None = None
        self.address = f"http://127.0.0.1:{port}"
        self.environment = os.environ | {
            "GPUQUEUE_WORKER__CREDENTIALS_FILE": str(directory / "worker.json"),
            "GPUQUEUE_WORKER__STATE_DIRECTORY": str(directory / "state"),
            "GPUQUEUE_GPU__TELEMETRY_INTERVAL_SECONDS": "0.1",
            "GPUQUEUE_EXECUTION__TERMINATION_GRACE_SECONDS": "2",
            "PYTHONPATH": str(SCRIPT.parents[2]),
            "TEST_GPUS": gpus,
        }

    def try_to_join(self, token: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "gpuqueue", "worker", "join", self.address],
            env=self.environment,
            input=token + "\n",
            text=True,
            capture_output=True,
            check=False,
        )

    def join(self, token: str) -> None:
        done = self.try_to_join(token)
        assert done.returncode == 0, done.stderr
        assert f"worker '{self.name}'" in done.stdout
        assert token not in done.stdout + done.stderr

    def start(self) -> None:
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(
                [sys.executable, SCRIPT], env=self.environment, stdout=log, stderr=log
            )

    def stop(self, signum: signal.Signals = signal.SIGTERM) -> int:
        assert self.process is not None
        self.process.send_signal(signum)
        code = self.process.wait(30)
        self.process = None
        return code


class Fleet:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.daemon = Daemon(directory)
        self.wire = Wire(self.daemon.port)
        self.machines: list[RemoteMachine] = []
        self.queue = self.start_daemon()

    def start_daemon(self) -> GPUQueue:
        self.queue = self.daemon.start(
            GPUQUEUE_SCHEDULER__WORKER_TIMEOUT_SECONDS="1.5",
            GPUQUEUE_GPU__STALE_TELEMETRY_SECONDS="1",
        )
        return self.queue

    def machine(self, name: str = "box", *, gpus: str = "GPU-b") -> RemoteMachine:
        """Add a machine, and wait until it can be used."""
        machine = RemoteMachine(self.directory / name, name, self.wire.port, gpus=gpus)
        machine.join(self.queue.add_worker(name).token)
        machine.start()
        self.machines.append(machine)
        self.wait_online(name)
        return machine

    def wait_online(self, name: str = "box") -> None:
        eventually(lambda: self.queue.get_worker(name).status == "online")

    def wait(self, job_id: str, *, timeout: float = 25) -> Job:
        return self.queue.wait(job_id, timeout=timeout, poll_interval=0.05)

    def close(self) -> None:
        for machine in self.machines:
            if machine.process is not None:
                machine.stop(signal.SIGKILL)
        self.wire.close()
        self.daemon.kill()


@pytest.fixture
def fleet(tmp_path: Path) -> Iterator[Fleet]:
    Path(os.environ["HOME"]).mkdir()
    fleet = Fleet(tmp_path)
    yield fleet
    fleet.close()


def test_a_job_on_a_worker(fleet: Fleet) -> None:
    fleet.machine()
    code = """
import json, os, sys
from gpuqueue.integrations.job import report_progress
report_progress(100, "nearly")
print(json.dumps(dict(os.environ)))
print("oops", file=sys.stderr)
"""
    job = fleet.wait(
        fleet.queue.submit(
            python(code),
            vram_gb=2,
            worker="box",
            environment={"MINE": "1"},
            working_dir=str(fleet.directory),
        ).id
    )
    assert job.status is JobStatus.COMPLETED
    assert (job.progress_percent, job.progress_message) == (100, "nearly")
    attempt = job.latest_attempt
    assert attempt is not None
    assert (attempt.worker, attempt.gpu_uuids, attempt.exit_code) == ("box", ["GPU-b"], 0)
    environment = json.loads(fleet.queue.get_logs(job.id).text)
    assert environment["CUDA_VISIBLE_DEVICES"] == "GPU-b"
    assert environment["GPUQUEUE_JOB_ID"] == job.id
    assert environment["GPUQUEUE_ATTEMPT_ID"] == attempt.id
    assert environment["GPUQUEUE_RESERVED_MEMORY_MB"] == "2048"
    assert environment["MINE"] == "1"
    assert not any("WORKER" in name for name in environment)
    assert fleet.queue.get_logs(job.id, stream="stderr").text == "oops\n"
    gpu = next(gpu for gpu in fleet.queue.list_gpus() if gpu.uuid == "GPU-b")
    assert (gpu.worker, gpu.telemetry.status, gpu.reservations.count) == ("box", "ok", 0)
    # Nothing is left on the worker once the daemon has it.
    eventually(lambda: not list((fleet.directory / "box/state/logs").rglob("*.log")))


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_a_private_certificate(fleet: Fleet) -> None:
    certificate, key = fleet.directory / "certificate.pem", fleet.directory / "key.pem"
    subprocess.run(
        [
            *("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256"),
            *(
                "-nodes",
                "-days",
                "2",
                "-subj",
                "/CN=test",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
            ),
            *("-keyout", key, "-out", certificate),
        ],
        check=True,
        capture_output=True,
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certificate, key)
    wire = Wire(fleet.daemon.port, tls)
    machine = RemoteMachine(fleet.directory / "box", "box", wire.port)
    machine.address = f"https://127.0.0.1:{wire.port}"
    fleet.machines.append(machine)
    token = fleet.queue.add_worker("box").token
    try:
        refused = machine.try_to_join(token)
        assert refused.returncode != 0
        assert "CERTIFICATE_VERIFY_FAILED" in refused.stderr
        machine.environment["GPUQUEUE_WORKER__CA_FILE"] = str(certificate)
        machine.join(token)
        machine.start()
        fleet.wait_online()
        code = "from gpuqueue.integrations.job import report_progress as r; r(100, 'encrypted')"
        job = fleet.wait(fleet.queue.submit(python(code), vram_gb=1, worker="box").id)
        assert (job.status, job.progress_message) == (JobStatus.COMPLETED, "encrypted")
    finally:
        wire.close()


def test_failures_are_reported_and_retried_like_local_ones(fleet: Fleet) -> None:
    fleet.machine()
    failing = fleet.queue.submit(python("exit(3)"), vram_gb=1, worker="box").id
    missing = fleet.queue.submit(
        ["true"], vram_gb=1, worker="box", working_dir="/does/not/exist", retries=2
    ).id
    slow = fleet.queue.submit(["sleep", "60"], vram_gb=1, worker="box", timeout_seconds=1).id
    job = fleet.wait(failing)
    assert (job.status, job.error_message) == (
        JobStatus.FAILED,
        "The process exited with code 3.",
    )
    job = fleet.wait(missing)
    assert job.status is JobStatus.FAILED
    assert "/does/not/exist" in (job.error_message or "")
    assert job.latest_attempt is not None
    assert job.latest_attempt.attempt_number == 1
    assert fleet.wait(slow).status is JobStatus.TIMED_OUT


def test_cancelling_stops_the_process(fleet: Fleet) -> None:
    fleet.machine()
    job = fleet.queue.submit(python("import time; time.sleep(600)"), vram_gb=1, worker="box").id
    pid = wait_running(fleet.queue, job)
    fleet.queue.cancel(job)
    assert fleet.wait(job).status is JobStatus.CANCELLED
    assert not is_running(pid)


def test_jobs_for_any_machine_use_all_of_them(fleet: Fleet) -> None:
    fleet.machine()
    hold = python("import time; time.sleep(1.5)")
    jobs = [fleet.queue.submit(hold, vram_gb=20, worker="any", exclusive=True).id for _ in range(2)]
    attempts = [fleet.wait(job).latest_attempt for job in jobs]
    assert {attempt.worker for attempt in attempts if attempt} == {None, "box"}
    starts = [attempt.started_at for attempt in attempts if attempt and attempt.started_at]
    assert abs((starts[0] - starts[1]).total_seconds()) < 1.4


def test_jobs_do_not_need_the_daemon_to_carry_on(fleet: Fleet) -> None:
    fleet.machine()
    go = fleet.directory / "go"
    code = f"""
import os, sys, time
from gpuqueue.integrations.job import report_progress
print("first", flush=True)
while not os.path.exists({str(go)!r}): time.sleep(0.05)
print("x" * 3_000_000)
report_progress(100, "after the restart")
print("last")
"""
    job = fleet.queue.submit(python(code), vram_gb=20, worker="box").id
    pid = wait_running(fleet.queue, job)
    fleet.daemon.kill()
    time.sleep(1)
    queue = fleet.start_daemon()
    assert is_running(pid)
    assert queue.get_job(job).status is JobStatus.RUNNING
    fleet.wait_online()
    go.touch()
    done = fleet.wait(job)
    assert done.status is JobStatus.COMPLETED
    assert done.progress_message == "after the restart"
    assert queue.get_logs(job).text == "first\n" + "x" * (64 * 1024 - 6)
    end = queue.get_logs(job, tail=1)
    assert (end.text, end.end_offset) == ("last\n", 3_000_000 + 12)


def test_a_job_that_ends_while_the_connection_is_down(fleet: Fleet) -> None:
    fleet.machine()
    go = fleet.directory / "go"
    code = f"""
import os, time
while not os.path.exists({str(go)!r}): time.sleep(0.05)
print("done")
"""
    job = fleet.queue.submit(python(code), vram_gb=20, worker="box").id
    pid = wait_running(fleet.queue, job)
    fleet.wire.cut()
    eventually(lambda: fleet.queue.get_worker("box").status == "offline")
    waiting = fleet.queue.submit(["true"], vram_gb=20, worker="box").id
    go.touch()
    eventually(lambda: not is_running(pid))
    time.sleep(1.5)
    # The daemon cannot know, so nothing changes.
    assert fleet.queue.get_job(job).status is JobStatus.RUNNING
    gpu = fleet.queue.get_gpu("GPU-b")
    assert (gpu.telemetry.status, gpu.reservations.count) == ("stale", 1)
    entry = fleet.queue.queue().waiting[0]
    assert (entry.job.id, entry.reason) == (waiting, "WORKER_UNAVAILABLE")
    fleet.wire.mend()
    done = fleet.wait(job)
    assert done.status is JobStatus.COMPLETED
    assert fleet.queue.get_logs(job).text == "done\n"
    # When it ended, not when that became known.
    assert done.finished_at is not None
    assert (done.finished_at - done.created_at).total_seconds() < 60
    assert fleet.wait(waiting).status is JobStatus.COMPLETED


def test_killing_a_worker_does_not_free_its_gpu(fleet: Fleet) -> None:
    machine = fleet.machine()
    job = fleet.queue.submit(python("import time; time.sleep(600)"), vram_gb=20, worker="box").id
    pid = wait_running(fleet.queue, job)
    machine.stop(signal.SIGKILL)
    try:
        eventually(lambda: fleet.queue.get_worker("box").status == "offline")
        assert is_running(pid)
        assert fleet.queue.get_job(job).status is JobStatus.RUNNING
        machine.start()
        fleet.wait_online()
        time.sleep(1)
        assert is_running(pid)
        assert fleet.queue.get_job(job).status is JobStatus.RUNNING
        fleet.queue.cancel(job)
        assert fleet.wait(job).status is JobStatus.CANCELLED
        assert not is_running(pid)
    finally:
        if is_running(pid):
            os.kill(pid, signal.SIGKILL)


def _has_machine_id() -> bool:
    try:
        return bool(Path("/etc/machine-id").read_text(encoding="ascii").strip())
    except (OSError, UnicodeDecodeError):
        return False


@pytest.mark.skipif(
    not _has_machine_id(),
    reason="Without /etc/machine-id, a worker that lost its data counts as another machine",
)
@pytest.mark.parametrize("survives", [True, False])
def test_a_worker_that_lost_its_data_looks_for_processes(fleet: Fleet, *, survives: bool) -> None:
    machine = fleet.machine()
    job = fleet.queue.submit(python("import time; time.sleep(600)"), vram_gb=20, worker="box").id
    pid = wait_running(fleet.queue, job)
    machine.stop(signal.SIGKILL)
    shutil.rmtree(machine.directory / "state")
    try:
        if not survives:
            os.kill(pid, signal.SIGKILL)
        machine.start()
        fleet.wait_online()
        if survives:
            time.sleep(1.5)
            assert is_running(pid)
            assert fleet.queue.get_job(job).status is JobStatus.RUNNING
            assert fleet.queue.get_gpu("GPU-b").reservations.count == 1
            os.kill(pid, signal.SIGKILL)
        done = fleet.wait(job)
        assert done.status is JobStatus.INTERRUPTED
        assert done.latest_attempt is not None
        assert done.latest_attempt.termination_reason == "worker_lost"
    finally:
        if is_running(pid):
            os.kill(pid, signal.SIGKILL)


def test_stopping_a_worker_stops_its_jobs_and_says_so(fleet: Fleet) -> None:
    machine = fleet.machine()
    code = "import time; print('started', flush=True); time.sleep(600)"
    job = fleet.queue.submit(python(code), vram_gb=1, worker="box").id
    pid = wait_running(fleet.queue, job)
    eventually(lambda: fleet.queue.get_logs(job).text)
    assert machine.stop() == 0
    # Already known, without waiting for the worker to be missed.
    done = fleet.queue.get_job(job)
    assert done.status is JobStatus.INTERRUPTED
    assert done.error_message == "The worker 'box' was stopped during the job."
    assert not is_running(pid)
    assert fleet.queue.get_worker("box").status == "offline"
    assert fleet.queue.get_logs(job).text == "started\n"


def test_two_processes_cannot_be_the_same_worker(fleet: Fleet) -> None:
    first = fleet.machine()
    second = RemoteMachine(fleet.directory / "copy", "box", fleet.wire.port)
    shutil.copy(first.directory / "worker.json", second.directory)
    second.start()
    fleet.machines.append(second)
    assert first.process is not None
    assert first.process.wait(20) == 3
    first.process = None
    assert "Another process has connected as worker 'box'" in first.log.read_text()
    job = fleet.queue.submit(["true"], vram_gb=1, worker="box").id
    assert fleet.wait(job).status is JobStatus.COMPLETED


def test_removing_a_worker(fleet: Fleet) -> None:
    machine = fleet.machine()
    job = fleet.queue.submit(python("import time; time.sleep(600)"), vram_gb=1, worker="box").id
    pid = wait_running(fleet.queue, job)
    with pytest.raises(ConflictError, match="still assigned"):
        fleet.queue.remove_worker("box")
    fleet.queue.remove_worker("box", force=True)
    assert fleet.queue.get_job(job).status is JobStatus.INTERRUPTED
    assert fleet.queue.list_workers() == []
    assert [gpu.uuid for gpu in fleet.queue.list_gpus()] == ["GPU-a"]
    # It is refused from now on. If it is added again, it is told that the job is over.
    eventually(lambda: "valid worker token" in machine.log.read_text())
    machine.join(fleet.queue.add_worker("box").token)
    machine.stop(signal.SIGKILL)
    machine.start()
    fleet.wait_online()
    eventually(lambda: not is_running(pid))
    assert fleet.queue.get_job(job).status is JobStatus.INTERRUPTED


def test_nothing_is_lost_or_run_twice_while_everything_breaks(fleet: Fleet) -> None:
    machine = fleet.machine(gpus="GPU-b,GPU-c")
    ran = fleet.directory / "ran"
    # Appending one short line is atomic.
    jobs = [
        fleet.queue.submit(
            ["sh", "-c", f"echo $GPUQUEUE_JOB_ID:$GPUQUEUE_ATTEMPT_ID >> {ran}; sleep 0.2"],
            vram_gb=8,
            worker="box",
        ).id
        for _ in range(30)
    ]
    for step in range(9):
        time.sleep(0.3)
        if step % 3 == 0:
            fleet.wire.cut()
            time.sleep(0.4)
            fleet.wire.mend()
        elif step % 3 == 1:
            machine.stop(signal.SIGKILL)
            machine.start()
        else:
            fleet.daemon.kill()
            fleet.start_daemon()
    results = [fleet.wait(job, timeout=60) for job in jobs]
    # Killing the worker interrupts what it was running, and nothing else goes wrong.
    assert {job.status for job in results} <= {JobStatus.COMPLETED, JobStatus.INTERRUPTED}
    assert sum(job.status is JobStatus.COMPLETED for job in results) >= 10
    lines = Counter(ran.read_text().split())
    assert set(lines.values()) == {1}
    started = Counter(line.split(":")[0] for line in lines)
    assert set(started.values()) == {1}  # Only never-started attempts were taken back.
    for job in results:
        if job.status is JobStatus.COMPLETED:
            assert started[job.id] == 1
    assert all(gpu.reservations.count == 0 for gpu in fleet.queue.list_gpus())


def test_a_daemon_that_only_manages_workers(database: Database) -> None:
    settings = Settings.model_validate({"gpu": {"backend": "none"}})
    assert settings.default_worker == "any"
    app = build_app(settings, database, provider=create_provider(settings.gpu), api_key=None)
    with TestClient(app, base_url="http://localhost") as client:
        health = client.get("/api/v1/health").json()
        assert health["components"]["gpu_backend"]["status"] == "ok"
        assert client.get("/api/v1/gpus").json() == {"items": []}
        assert client.get("/api/v1/system/info").json()["default_worker"] == "any"
        body = {"command": ["true"], "resources": {"vram_gb": 1}}
        job = client.post("/api/v1/jobs", json=body).json()["id"]
        assert client.get(f"/api/v1/jobs/{job}").json()["resources"]["worker"] == "any"
