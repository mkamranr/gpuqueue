"""The MVP acceptance scenario, on this machine's GPU.

    uv run python scripts/acceptance.py

It starts its own daemon with temporary data, so it does not disturb an installed one, and runs
small jobs that allocate GPU memory through the NVIDIA driver. No AI framework is needed. It takes
about a minute and needs about 0.5 GB of free GPU memory besides the safety margin.

``--no-cuda`` skips the allocation, to try the scenario without a usable GPU driver. That says
nothing about real hardware, and the result says so.
"""

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from gpuqueue import GPUQueue, __version__
from gpuqueue.execution.proc import read_process
from gpuqueue.sdk import JobStatus
from gpuqueue.sdk.models import GPU, Job

ALLOCATED_MB = 256
GRACE_SECONDS = 3
SAFETY_MARGIN_GB = 1.5

# Each job starts a child that ignores SIGTERM, so ending the job takes SIGKILL to the whole group.
WORKLOAD = f"""
import ctypes, json, os, subprocess, sys, time, urllib.request

def report(percent, message):
    request = urllib.request.Request(
        os.environ["GPUQUEUE_PROGRESS_URL"],
        json.dumps({{"progress_percent": percent, "progress_message": message}}).encode(),
        {{"Authorization": "Bearer " + os.environ["GPUQUEUE_PROGRESS_TOKEN"],
          "Content-Type": "application/json"}},
    )
    urllib.request.urlopen(request, timeout=5).close()

def allocate():
    cuda = ctypes.CDLL("libcuda.so.1")
    def call(name, *arguments):
        code = getattr(cuda, name)(*arguments)
        if code:
            sys.exit(f"{{name}} failed with CUDA error {{code}}")
    count, device, context = ctypes.c_int(), ctypes.c_int(), ctypes.c_void_p()
    uuid, address = (ctypes.c_ubyte * 16)(), ctypes.c_uint64()
    size = ctypes.c_size_t({ALLOCATED_MB} * 1024 * 1024)
    call("cuInit", 0)
    call("cuDeviceGetCount", ctypes.byref(count))
    call("cuDeviceGet", ctypes.byref(device), 0)
    call("cuDeviceGetUuid", uuid, device)
    call("cuCtxCreate_v2", ctypes.byref(context), 0, device)
    call("cuMemAlloc_v2", ctypes.byref(address), size)
    call("cuMemsetD8_v2", address, ctypes.c_ubyte(1), size)
    text = bytes(uuid).hex()
    parts = text[:8], text[8:12], text[12:16], text[16:20], text[20:]
    return {{"visible_gpus": count.value, "uuid": "GPU-" + "-".join(parts)}}

mode, cuda = sys.argv[1:]
facts = allocate() if cuda == "cuda" else {{}}
child = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True)"
process = subprocess.Popen(
    [sys.executable, "-c", child + "; time.sleep(600)"], stdout=subprocess.PIPE
)
process.stdout.readline()
report(50, "holding memory")
print(json.dumps({{"pids": [os.getpid(), process.pid], **facts}}), flush=True)
if mode == "hold":
    time.sleep(600)
process.kill()
process.wait()
"""


class Failed(Exception):
    """An expectation was not met."""


def expect(condition: object, message: str) -> None:
    if not condition:
        raise Failed(message)


def until[T](probe: Callable[[], T | None], what: str, *, seconds: float = 60) -> T:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if (value := probe()) is not None:
            return value
        time.sleep(0.1)
    raise Failed(f"timed out waiting for {what}")


def is_running(pid: int) -> bool:
    info = read_process(pid)
    return info is not None and info.alive


class Scenario:
    def __init__(self, directory: Path, *, serve: Sequence[str], cuda: bool, gpu: str | None):
        self.directory = directory
        self.serve = serve
        self.cuda = cuda
        self.wanted_gpu = gpu
        self.checks: list[str] = []
        self.daemon: subprocess.Popen[bytes] | None = None
        self.pids: set[int] = set()
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
        endpoint = f"http://127.0.0.1:{port}"
        inherited = {k: v for k, v in os.environ.items() if not k.startswith("GPUQUEUE_")}
        self.environment = inherited | {
            "HOME": str(directory),
            "GPUQUEUE_SERVER__PORT": str(port),
            "GPUQUEUE_GPU__SAFETY_MARGIN_GB": str(SAFETY_MARGIN_GB),
        }
        self.start_daemon()
        key = (directory / ".local/share/gpuqueue/api_key").read_text()
        self.queue = GPUQueue(endpoint, api_key=key)

    def passed(self, message: str) -> None:
        self.checks.append(message)
        print(f"  ok  {message}", flush=True)

    # The daemon

    def start_daemon(self) -> None:
        with (self.directory / "daemon.log").open("ab") as log:
            self.daemon = subprocess.Popen(self.serve, env=self.environment, stdout=log, stderr=log)

        def answers() -> bool | None:
            assert self.daemon is not None  # noqa: S101
            expect(self.daemon.poll() is None, "the daemon stopped by itself")
            result = self.cli("status", check=False)
            return True if result.returncode == 0 else None

        until(answers, "the daemon to start")

    def stop_daemon(self, signum: signal.Signals) -> None:
        if self.daemon is not None:
            self.daemon.send_signal(signum)
            self.daemon.wait(60)
            self.daemon = None

    def cli(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [sys.executable, "-m", "gpuqueue", *arguments],
            env=self.environment,
            capture_output=True,
            text=True,
            check=False,
        )
        expect(not check or result.returncode == 0, f"gpuqueue {arguments[0]}: {result.stderr}")
        return result

    # Jobs

    def command(self, mode: str) -> list[str]:
        return [sys.executable, "-c", WORKLOAD, mode, "cuda" if self.cuda else "none"]

    def reaches(self, job_id: str, status: JobStatus) -> Job:
        def probe() -> Job | None:
            job = self.queue.get_job(job_id)
            if job.status.is_terminal and job.status is not status:
                errors = self.queue.get_logs(job_id, stream="stderr").text
                raise Failed(f"a job ended as {job.status}: {job.error_message} {errors}")
            return job if job.status is status else None

        return until(probe, f"a job to be {status}")

    def facts(self, job_id: str) -> dict[str, object]:
        """Return what the workload printed once it was holding memory."""
        text = until(lambda: self.queue.get_logs(job_id).text or None, "output of a job")
        facts: dict[str, object] = json.loads(text)
        pids = facts["pids"]
        assert isinstance(pids, list)  # noqa: S101
        self.pids.update(pids)
        return facts

    def choose_gpu(self) -> GPU:
        def probe() -> list[GPU] | None:
            return [gpu for gpu in self.queue.list_gpus() if gpu.telemetry.metrics] or None

        gpus = until(probe, "a readable GPU")
        if self.wanted_gpu:
            gpus = [gpu for gpu in gpus if gpu.uuid == self.wanted_gpu]
            expect(gpus, f"there is no GPU {self.wanted_gpu}")
        return max(gpus, key=lambda gpu: gpu.total_memory_mb - used_mb(gpu))

    def cancel_and_check(self, job_id: str, pids: Sequence[int]) -> None:
        """Cancel a job and watch that its reservation outlives its processes."""
        self.queue.cancel(job_id)
        saw_held = False

        def released() -> bool | None:
            nonlocal saw_held
            events = self.queue.get_events(job_id, limit=500).items
            # Read afterwards: a process seen now was also running when the events were read.
            running = any(map(is_running, pids))
            if any(event.event_type == "resource.released" for event in events):
                expect(not running, "the reservation was released while a process was running")
                return True
            saw_held = saw_held or running
            return None

        until(released, "the reservation to be released")
        expect(saw_held, "the termination was too fast to observe")
        self.reaches(job_id, JobStatus.CANCELLED)

    def run(self) -> GPU:
        self.passed(f"1   GPUQueue {__version__} is installed")
        health = self.queue.health()
        backend = health.components.gpu_backend
        expect(backend.status == "ok", f"the GPU backend has a problem: {backend.detail}")
        self.passed("2   the daemon runs and its GPU backend is ok")
        gpu = self.choose_gpu()
        expect(gpu.uuid in self.cli("gpu", "list").stdout, "gpu list does not show the GPU")
        self.passed(f"3   gpu list shows {gpu.name}, {gpu.total_memory_mb} MB")

        # Two of these cannot fit at once, whatever else is using the GPU.
        usable = (gpu.total_memory_mb - used_mb(gpu)) / 1024 - SAFETY_MARGIN_GB
        vram = round(usable * 0.6, 2)
        expect(vram * 1024 > ALLOCATED_MB * 2, "too little GPU memory is free for this scenario")
        first = self.queue.submit(
            self.command("hold"),
            name="first",
            gpu=gpu.uuid,
            vram_gb=vram,
            termination_grace_seconds=GRACE_SECONDS,
        ).id
        self.reaches(first, JobStatus.RUNNING)
        options = ["--name", "second", "--gpu", gpu.uuid, "--vram", str(vram)]
        second = self.cli("submit", *options, "--", *self.command("finish")).stdout.strip()
        names = {job.id: job.name for job in self.queue.list_jobs().items}
        expect(names == {first: "first", second: "second"}, f"unexpected jobs: {names}")
        self.passed(f"4-5 two jobs of {vram} GB were submitted, by SDK and CLI, and are stored")

        self.reaches(second, JobStatus.WAITING)
        reasons = json.dumps(self.queue.get_events(second).items[-1].payload)
        expect("INSUFFICIENT_MEMORY" in reasons, f"unexpected reason: {reasons}")
        self.passed("6-7 the second waits, because of INSUFFICIENT_MEMORY")

        facts = self.facts(first)
        self.passed("8   the first runs and its output is captured")
        job = self.queue.get_job(first)
        expect(job.progress_percent == 50, "the reported progress did not arrive")
        self.passed("9   its status and progress can be queried")
        if self.cuda:
            self.check_cuda(gpu, facts)

        pids = facts["pids"]
        assert isinstance(pids, list)  # noqa: S101
        expect(self.queue.get_job(second).status is JobStatus.WAITING, "the second did not wait")
        self.cancel_and_check(first, pids)
        self.passed("10-12 cancelling ended the process and its child, and only then freed the GPU")
        self.reaches(second, JobStatus.COMPLETED)
        self.passed("13  the second then ran and completed")

        def history() -> object:
            return [
                (self.queue.get_job(job_id), self.queue.get_events(job_id, limit=500))
                for job_id in (first, second)
            ]

        before = history()
        self.stop_daemon(signal.SIGTERM)
        self.start_daemon()
        expect(history() == before, "the history changed")
        self.passed("14-15 jobs and events are unchanged after a restart")

        third = self.queue.submit(
            self.command("hold"),
            gpu=gpu.uuid,
            vram_gb=vram,
            termination_grace_seconds=GRACE_SECONDS,
        ).id
        self.reaches(third, JobStatus.RUNNING)
        pids = self.facts(third)["pids"]
        assert isinstance(pids, list)  # noqa: S101
        self.stop_daemon(signal.SIGKILL)
        self.start_daemon()
        expect(all(map(is_running, pids)), "the restarted daemon stopped a running job")
        expect(self.queue.get_job(third).status is JobStatus.RUNNING, "the job was given up")
        expect(self.queue.get_gpu(gpu.uuid).reservations.count == 1, "its reservation was lost")
        self.cancel_and_check(third, pids)
        self.passed("16  a job that outlived a killed daemon kept its GPU and could be cancelled")
        self.passed("17  both the SDK and the CLI were used")
        return gpu

    def check_cuda(self, gpu: GPU, facts: dict[str, object]) -> None:
        expect(facts["visible_gpus"] == 1, f"the job saw {facts['visible_gpus']} GPUs")
        expect(facts["uuid"] == gpu.uuid, f"the job was on {facts['uuid']}, not {gpu.uuid}")
        self.passed("*   CUDA in the job sees only the assigned GPU, confirmed by its UUID")

        def measured() -> int | None:
            rise = used_mb(self.queue.get_gpu(gpu.uuid)) - used_mb(gpu)
            return rise if rise >= ALLOCATED_MB * 0.9 else None

        rise = until(measured, "the allocation to appear in telemetry", seconds=20)
        self.passed(f"*   telemetry shows the job's memory: {rise} MB more in use")

    def close(self) -> None:
        for pid in self.pids:
            # Only what is certainly from this run: the workload carries it in its command line.
            try:
                ours = b"sleep(600)" in Path(f"/proc/{pid}/cmdline").read_bytes()
            except OSError:
                continue
            if ours:
                os.kill(pid, signal.SIGKILL)
        self.stop_daemon(signal.SIGTERM)
        self.queue.close()


def used_mb(gpu: GPU) -> int:
    metrics = gpu.telemetry.metrics
    if metrics is None or metrics.used_memory_mb is None:
        raise Failed(f"the memory use of {gpu.uuid} cannot be read")
    return metrics.used_memory_mb


def main(argv: Sequence[str] | None = None, *, serve: Sequence[str] | None = None) -> int:
    """``serve`` replaces the daemon's command, for testing this script."""
    parser = argparse.ArgumentParser(description="Run the MVP acceptance scenario.")
    parser.add_argument("--gpu", help="UUID of the GPU to use; by default the one with most room")
    parser.add_argument("--no-cuda", action="store_true", help="do not allocate GPU memory")
    options = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="gpuqueue-acceptance-") as name:
        directory = Path(name)
        scenario = None
        try:
            scenario = Scenario(
                directory,
                serve=serve or [sys.executable, "-m", "gpuqueue", "serve"],
                cuda=not options.no_cuda,
                gpu=options.gpu,
            )
            gpu = scenario.run()
            driver = scenario.queue.system_info().gpu_driver_version
        except Exception as exc:
            print(f"FAILED: {exc}\n\nThe daemon's last messages:")
            log = directory / "daemon.log"
            print("\n".join(log.read_text().splitlines()[-15:]) if log.exists() else "none")
            return 1
        finally:
            if scenario is not None:
                scenario.close()
    if options.no_cuda:
        print("\nPassed WITHOUT CUDA. This does not validate any hardware.")
    else:
        print(
            f"\nPassed with CUDA on {gpu.name}, driver {driver}, Python {sys.version.split()[0]}."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
