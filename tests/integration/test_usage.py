"""Measured memory: attributing it to attempts, and estimating from it."""

import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from gpuqueue.core import JobLifecycle
from gpuqueue.core.estimates import estimate_memory
from gpuqueue.database import Database
from gpuqueue.domain import JobSpec, JobStatus
from gpuqueue.execution import UsageRecorder
from gpuqueue.hardware.models import DiscoveredGPU, GPUMetrics
from gpuqueue.sdk import GPUQueue, InvalidRequestError
from gpuqueue.telemetry import DeviceSnapshot, HardwareSnapshot
from tests.integration.support import KEY


def sample(now: datetime, **by_gpu: dict[int, int] | None) -> HardwareSnapshot:
    return HardwareSnapshot(
        now,
        tuple(
            DeviceSnapshot(
                DiscoveredGPU(f"GPU-{name}", index, "T", 24576),
                GPUMetrics(process_memory_mb=processes),
            )
            for index, (name, processes) in enumerate(by_gpu.items())
        ),
    )


def run(database: Database, now: datetime, *, group: str | None = None, name: str = "n") -> str:
    """Start a job on two GPUs and return its attempt's ID."""
    with database.write() as uow:
        for index, uuid in enumerate(("GPU-a", "GPU-b")):
            uow.gpus.upsert(
                uuid=uuid, current_index=index, name="T", total_memory_mb=24576, now=now
            )
        lifecycle = JobLifecycle(uow, now=now)
        spec = {"command": ["x"], "name": name, "group": group, "resources": {"vram_gb": 1}}
        job = lifecycle.submit(JobSpec.model_validate(spec))
        _, attempt = lifecycle.schedule(job.id, expected=job.status, gpu_uuids=["GPU-a", "GPU-b"])
        for expected, target in (
            (JobStatus.SCHEDULED, JobStatus.STARTING),
            (JobStatus.STARTING, JobStatus.RUNNING),
        ):
            lifecycle.advance(job.id, expected=expected, target=target)
    return attempt.id


def test_memory_belongs_to_the_attempt_in_the_environment(
    database: Database, now: datetime
) -> None:
    attempt_id = run(database, now)
    environment = os.environ | {"GPUQUEUE_ATTEMPT_ID": attempt_id}
    code = "import sys; print(1, flush=True); sys.stdin.read()"
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        for env in (environment, environment, dict(os.environ))
    ]
    try:
        for process in processes:
            assert process.stdout
            process.stdout.readline()  # It has replaced the environment of this process.
        one, two, stranger = (process.pid for process in processes)
        recorder = UsageRecorder(database)
        recorder.record(sample(now, a={one: 1000, two: 500, stranger: 9000}, b={one: 10}))
        recorder.record(sample(now, a={one: 700}, b=None))
        recorder.record(sample(now, a={2**22 + 1: 5000}))  # No such process.
        with database.read() as uow:
            peaks = {
                item.gpu_uuid: item.peak_memory_mb
                for item in uow.reservations.list_held_for_attempt(attempt_id)
            }
            assert peaks == {"GPU-a": 1500, "GPU-b": 10}
            assert uow.reservations.peak_memory_mb(attempt_id) == 1500
        # A new daemon has forgotten the peak, but the database has not.
        UsageRecorder(database).record(sample(now, a={one: 5}))
        with database.read() as uow:
            assert uow.reservations.peak_memory_mb(attempt_id) == 1500
    finally:
        for process in processes:
            process.communicate(b"")


@pytest.mark.parametrize(
    ("peaks", "vram_gb"),
    [
        ([], None),
        ([1000, 1000], None),
        ([100, 100, 100], 0.4),  # At least 256 MB more.
        ([10240, 8000, 9000], 11.0),  # A tenth more than the most.
    ],
)
def test_estimates(peaks: list[int], vram_gb: float | None) -> None:
    estimate = estimate_memory(peaks)
    assert (estimate.runs, estimate.vram_gb) == (len(peaks), vram_gb)


def test_only_like_and_completed_runs_count(database: Database, now: datetime) -> None:
    def finish(peak: int | None, target: JobStatus = JobStatus.COMPLETED, **who: str) -> None:
        attempt_id = run(database, now, **who)
        with database.write() as uow:
            if peak is not None:
                uow.reservations.record_usage(attempt_id, "GPU-a", used_memory_mb=peak)
                uow.reservations.record_usage(attempt_id, "GPU-b", used_memory_mb=1)
            job_id = uow.attempts.get(attempt_id).job_id
            JobLifecycle(uow, now=now).advance(job_id, expected=JobStatus.RUNNING, target=target)

    finish(100)
    finish(200)
    finish(None)
    finish(9000, JobStatus.FAILED)
    finish(9000, name="other")
    finish(300, group="g")
    with database.read() as uow:
        listed = uow.reservations.list_peaks
        assert sorted(listed(name="n", group=None, limit=9)) == [100, 200]
        assert list(listed(name="n", group="g", limit=9)) == [300]
        assert len(listed(name="n", group=None, limit=1)) == 1


@pytest.mark.parametrize("runs", [2, 3])
def test_submitting_with_an_estimate(
    database: Database, endpoint: str, now: datetime, tmp_path: Path, runs: int
) -> None:
    for _ in range(runs):
        attempt_id = run(database, now)
        with database.write() as uow:
            uow.reservations.record_usage(attempt_id, "GPU-a", used_memory_mb=2048)
            job_id = uow.attempts.get(attempt_id).job_id
            JobLifecycle(uow, now=now).advance(
                job_id, expected=JobStatus.RUNNING, target=JobStatus.COMPLETED
            )
    result = subprocess.run(
        [
            *(sys.executable, "-m", "gpuqueue", "submit", "--vram", "auto", "--name", "n"),
            *("-o", "json", "--", "true"),
        ],
        env=os.environ | {"GPUQUEUE_ENDPOINT": endpoint, "GPUQUEUE_API_KEY": KEY},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    if runs == 2:
        assert result.returncode == 2
        assert "Only 2 completed jobs" in result.stderr
        return
    assert "Reserving 2.3 GB, as the last 3 runs used up to 2.0 GB" in result.stderr
    with GPUQueue(endpoint, api_key=KEY) as queue:
        job = queue.get_job(json.loads(result.stdout)["id"])
        assert job.resources.vram_gb == 2.3
        with pytest.raises(InvalidRequestError):
            queue.estimate_memory("")


def test_a_failing_listener_does_not_disturb_telemetry(
    database: Database, provider: object, clock: object
) -> None:
    from gpuqueue.config import GPUConfig
    from gpuqueue.hardware.discovery import DeviceRegistry
    from gpuqueue.hardware.fake import FakeHardwareProvider
    from gpuqueue.telemetry import TelemetryCollector

    def fail(_: HardwareSnapshot) -> None:
        raise RuntimeError("broken")

    fake = FakeHardwareProvider()
    device = fake.add_gpu("GPU-a")
    fake.metrics["GPU-a"] = replace(fake.metrics["GPU-a"], process_memory_mb={1: 1})
    collector = TelemetryCollector(fake, DeviceRegistry(database), GPUConfig(), on_sample=fail)
    collector.collect_once()
    snapshot = collector.state().snapshot
    assert snapshot
    assert snapshot.devices[0].device == device
