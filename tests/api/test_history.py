"""Telemetry history and job statistics."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.api.schemas.gpus import GPUHistoryResponse
from gpuqueue.core import JobLifecycle, Outcome, StatisticsReader
from gpuqueue.core.statistics import Distribution
from gpuqueue.domain import JobStatus
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.telemetry import TelemetryCollector
from tests.api.support import error, submit

STATISTICS = "/api/v1/system/statistics"


@pytest.fixture
def client(components: Components, provider: FakeHardwareProvider) -> Iterator[TestClient]:
    provider.add_gpu("GPU-a")
    provider.add_gpu("GPU-b")
    components.telemetry.collect_once()
    app = create_app(components, api_key=None)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def test_history_is_thinned_and_bounded(
    telemetry: TelemetryCollector, provider: FakeHardwareProvider, clock: Any
) -> None:
    provider.add_gpu("GPU-a")
    start = clock.utc()
    for _ in range(4000 // 2):
        telemetry.collect_once()
        clock.advance(2)
    samples = telemetry.history.since(start)
    assert len(samples) == 361  # An hour, not the 2000 cycles.
    gaps = {b.sampled_at - a.sampled_at for a, b in pairwise(samples)}
    assert gaps == {timedelta(seconds=10)}
    recent = telemetry.history.since(clock.utc() - timedelta(minutes=1))
    assert len(recent) == 6


def test_history_shows_gaps(
    telemetry: TelemetryCollector, provider: FakeHardwareProvider, clock: Any
) -> None:
    start = clock.utc()
    provider.add_gpu("GPU-a", used_memory_mb=100)
    telemetry.collect_once()
    clock.advance(10)
    provider.unavailable_reason = "No driver."
    telemetry.collect_once()
    response = GPUHistoryResponse.build(
        {"GPU-a": telemetry.history.since(start)}, interval_seconds=10
    )
    assert [sample.used_memory_mb for sample in response.items[0].samples] == [100, None]


def test_history_continues_if_the_clock_is_set_back(
    telemetry: TelemetryCollector, clock: Any
) -> None:
    telemetry.collect_once()
    clock.advance(-3600)
    telemetry.collect_once()
    assert len(telemetry.history.since(clock.utc())) == 2


def test_history_endpoint(client: TestClient) -> None:
    body = client.get("/api/v1/gpus/history").json()
    assert body["sample_interval_seconds"] == 10
    assert [item["uuid"] for item in body["items"]] == ["GPU-a", "GPU-b"]
    error(client.get("/api/v1/gpus/history", params={"minutes": 61}), 422, "VALIDATION_ERROR")


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([], Distribution(0, None, None)),
        ([5.0], Distribution(1, 5, 5)),
        ([3.0, 1.0, 2.0], Distribution(3, 2, 3)),
        ([float(n) for n in range(1, 101)], Distribution(100, 50, 95)),
    ],
)
def test_distribution(values: list[float], expected: Distribution) -> None:
    assert Distribution.of(values) == expected


class History:
    """Creates jobs that ran in the past."""

    def __init__(self, client: TestClient, components: Components, clock: Any) -> None:
        self.client = client
        self.database = components.database
        self.clock = clock

    def add(
        self,
        started: datetime,
        *,
        wait: float = 0,
        ran: float | None,
        status: JobStatus = JobStatus.COMPLETED,
        gpu: str = "GPU-a",
    ) -> None:
        now = self.clock.utc()
        submitted = started - timedelta(seconds=wait)
        self.clock.advance((submitted - now).total_seconds())
        job_id = submit(self.client)
        self.clock.advance((now - submitted).total_seconds())
        with self.database.write() as uow:
            lifecycle = JobLifecycle(uow, now=started)
            _, attempt = lifecycle.schedule(job_id, expected=JobStatus.QUEUED, gpu_uuids=[gpu])
            lifecycle.advance(job_id, expected=JobStatus.SCHEDULED, target=JobStatus.STARTING)
            uow.attempts.record_process(
                attempt.id, pid=1, pgid=1, process_start_identity="x", now=started
            )
            lifecycle.advance(job_id, expected=JobStatus.STARTING, target=JobStatus.RUNNING)
            if ran is not None:
                JobLifecycle(uow, now=started + timedelta(seconds=ran)).conclude(
                    job_id,
                    target=status,
                    outcome=Outcome(termination_reason="exited", exit_code=0),
                    retry_delay=None,
                )


def test_statistics_without_jobs(client: TestClient) -> None:
    body = client.get(STATISTICS, params={"days": 2}).json()
    assert [day["date"] for day in body["days"]] == ["2025-12-31", "2026-01-01"]
    assert set(body["days"][0]["outcomes"].values()) == {0}
    assert body["wait_seconds"] == {"count": 0, "median": None, "p95": None}
    assert body["gpus"] == [
        {"uuid": "GPU-a", "job_seconds": 0},
        {"uuid": "GPU-b", "job_seconds": 0},
    ]


def test_statistics(client: TestClient, components: Components, clock: Any, now: datetime) -> None:
    midnight = now.replace(hour=0)
    history = History(client, components, clock)
    history.add(midnight - timedelta(days=9), ran=60)  # Before the window.
    history.add(midnight - timedelta(days=1) + timedelta(hours=1), wait=30, ran=600)
    history.add(midnight + timedelta(hours=1), wait=10, ran=60, status=JobStatus.FAILED)
    history.add(midnight + timedelta(hours=2), wait=20, ran=120, gpu="GPU-b")
    history.add(now - timedelta(hours=3), wait=5, ran=None, gpu="GPU-b")  # Still running.

    body = client.get(STATISTICS, params={"days": 2}).json()
    yesterday, today = body["days"]
    assert (yesterday["outcomes"]["COMPLETED"], yesterday["outcomes"]["FAILED"]) == (1, 0)
    assert (today["outcomes"]["COMPLETED"], today["outcomes"]["FAILED"]) == (1, 1)
    assert body["wait_seconds"] == {"count": 4, "median": 10, "p95": 30}
    assert body["run_seconds"] == {"count": 3, "median": 120, "p95": 600}
    assert [gpu["job_seconds"] for gpu in body["gpus"]] == [660, 120 + 3 * 3600]


def test_days_begin_at_local_midnight(
    client: TestClient, components: Components, clock: Any, now: datetime
) -> None:
    # 22:00 UTC on the 31st is already the 1st at UTC+4.
    late = now.replace(hour=0) - timedelta(hours=2)
    History(client, components, clock).add(late, ran=60)
    by_offset = {}
    for offset in (0, 240):
        params = {"days": 2, "utc_offset_minutes": offset}
        days = client.get(STATISTICS, params=params).json()["days"]
        by_offset[offset] = [day["outcomes"]["COMPLETED"] for day in days]
    assert by_offset == {0: [1, 0], 240: [0, 1]}


def test_runs_are_counted_only_within_the_window(
    client: TestClient, components: Components, clock: Any, now: datetime
) -> None:
    midnight = now.replace(hour=0)
    History(client, components, clock).add(midnight - timedelta(hours=1), ran=2 * 3600)
    reader: StatisticsReader = components.statistics
    result = reader.read(days=1, utc_offset=timedelta(0))
    assert result.gpu_job_seconds["GPU-a"] == 3600
    assert (result.runs.median, result.waits.count) == (7200, 0)
