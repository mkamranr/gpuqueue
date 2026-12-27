"""The endpoint for Prometheus. The names and labels here are a promise; see compatibility.md."""

import re
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from gpuqueue import __version__
from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.api.prometheus import Exposition
from gpuqueue.config import DatabaseConfig, ExecutionConfig, NotifierConfig, Settings
from gpuqueue.core import JobLifecycle
from gpuqueue.domain import AttemptStatus, JobStatus
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.hardware.models import GPUMetrics
from gpuqueue.metrics import SLOW, RuntimeMetrics
from tests.api.support import submit

EXPECTED: dict[str, tuple[str, set[str]]] = {
    "gpuqueue_active_attempts": ("gauge", set()),
    "gpuqueue_attempt_duration_seconds": ("histogram", {"le"}),
    "gpuqueue_build_info": ("gauge", {"version"}),
    "gpuqueue_database_size_bytes": ("gauge", set()),
    "gpuqueue_disk_free_bytes": ("gauge", {"used_for"}),
    "gpuqueue_finished_attempts": ("counter", {"status"}),
    "gpuqueue_gpu_enabled": ("gauge", {"gpu"}),
    "gpuqueue_gpu_info": ("gauge", {"gpu", "index", "name", "worker"}),
    "gpuqueue_gpu_jobs": ("gauge", {"gpu"}),
    "gpuqueue_gpu_memory_free_bytes": ("gauge", {"gpu"}),
    "gpuqueue_gpu_memory_reserved_bytes": ("gauge", {"gpu"}),
    "gpuqueue_gpu_memory_total_bytes": ("gauge", {"gpu"}),
    "gpuqueue_gpu_memory_used_bytes": ("gauge", {"gpu"}),
    "gpuqueue_gpu_power_watts": ("gauge", {"gpu"}),
    "gpuqueue_gpu_temperature_celsius": ("gauge", {"gpu"}),
    "gpuqueue_gpu_up": ("gauge", {"gpu"}),
    "gpuqueue_gpu_utilization_ratio": ("gauge", {"gpu"}),
    "gpuqueue_http_request_duration_seconds": ("histogram", {"le", "method", "route"}),
    "gpuqueue_http_requests": ("counter", {"method", "route", "status"}),
    "gpuqueue_jobs": ("gauge", {"status"}),
    "gpuqueue_notifications": ("counter", {"notifier", "result"}),
    "gpuqueue_oldest_waiting_job_age_seconds": ("gauge", set()),
    "gpuqueue_recovered_attempts": ("counter", set()),
    "gpuqueue_scheduler_cycle_duration_seconds": ("histogram", {"le"}),
    "gpuqueue_scheduler_failed_cycles": ("counter", set()),
    "gpuqueue_scheduler_last_success_age_seconds": ("gauge", set()),
    "gpuqueue_scheduling_delay_seconds": ("histogram", {"le"}),
    "gpuqueue_start_time_seconds": ("gauge", set()),
    "gpuqueue_surviving_attempts": ("gauge", set()),
    "gpuqueue_worker_active_attempts": ("gauge", {"worker"}),
    "gpuqueue_worker_enabled": ("gauge", {"worker"}),
    "gpuqueue_worker_up": ("gauge", {"worker"}),
}
"""Kind and labels. The parser leaves out the ``_total`` of counters."""


@pytest.fixture
def client(components: Components, database_config: DatabaseConfig, tmp_path: Path) -> TestClient:
    settings = Settings(
        database=database_config,
        execution=ExecutionConfig(log_directory=tmp_path),
        notifications={"team": NotifierConfig(type="webhook")},
    )
    components = replace(components, settings=settings)
    return TestClient(create_app(components, api_key=None), base_url="http://127.0.0.1")


def scrape(client: TestClient) -> dict[str, Any]:
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "text/plain; version=0.0.4; charset=utf-8"
    return {family.name: family for family in text_string_to_metric_families(response.text)}


def values(family: Any, *labels: str) -> dict[Any, float]:
    return {
        tuple(sample.labels[label] for label in labels): sample.value for sample in family.samples
    }


def test_all_metrics(
    client: TestClient, components: Components, provider: FakeHardwareProvider, now: datetime
) -> None:
    provider.add_gpu("GPU-a")
    provider.metrics["GPU-a"] = GPUMetrics(
        used_memory_mb=1000,
        free_memory_mb=23576,
        gpu_utilization_percent=50,
        temperature_celsius=61,
        power_watts=220.5,
    )
    components.telemetry.collect_once()
    components.workers.add("box")
    waiting, holding = submit(client), submit(client, resources={"vram_gb": 2})
    with components.database.write() as uow:
        JobLifecycle(uow, now=now).schedule(holding, expected=JobStatus.QUEUED, gpu_uuids=["GPU-a"])
    metrics = components.metrics
    metrics.scheduler_started()
    metrics.scheduler_cycle(0.002, failed=False)
    metrics.scheduler_cycle(99, failed=True)
    metrics.scheduling_delay(3)
    metrics.attempt_finished(AttemptStatus.FAILED, seconds=100)
    metrics.notification("team", "delivered")

    found = scrape(client)
    described = {
        name: (family.type, {label for item in family.samples for label in item.labels})
        for name, family in found.items()
    }
    assert described == EXPECTED
    assert all(family.documentation.endswith(".") for family in found.values())

    assert values(found["gpuqueue_build_info"], "version") == {(__version__,): 1}
    jobs = values(found["gpuqueue_jobs"], "status")
    assert (jobs["QUEUED",], jobs["SCHEDULED",], jobs["FAILED",]) == (1, 1, 0)
    assert len(jobs) == len(JobStatus)
    assert found["gpuqueue_oldest_waiting_job_age_seconds"].samples[0].value > 0
    assert values(found["gpuqueue_finished_attempts"], "status")["FAILED",] == 1
    assert values(found["gpuqueue_scheduler_failed_cycles"]) == {(): 1}
    for name, expected in {
        "memory_total_bytes": 24576 * 1024**2,
        "memory_used_bytes": 1000 * 1024**2,
        "memory_free_bytes": 23576 * 1024**2,
        "memory_reserved_bytes": 2048 * 1024**2,
        "utilization_ratio": 0.5,
        "temperature_celsius": 61,
        "power_watts": 220.5,
        "up": 1,
        "enabled": 1,
        "jobs": 1,
    }.items():
        assert values(found[f"gpuqueue_gpu_{name}"], "gpu") == {("GPU-a",): expected}, name
    assert values(found["gpuqueue_worker_up"], "worker") == {("box",): 0}
    assert values(found["gpuqueue_notifications"], "notifier", "result") == {
        ("team", "delivered"): 1,
        ("team", "failed"): 0,
        ("team", "dropped"): 0,
    }
    # A second time, because the first request is only counted when it has been answered.
    requests = values(scrape(client)["gpuqueue_http_requests"], "method", "route", "status")
    assert requests["POST", "/api/v1/jobs", "202"] == 2
    assert requests["GET", "/metrics", "200"] == 1
    assert waiting


def test_histogram(client: TestClient, components: Components) -> None:
    for seconds in (0.5, 1, 1.5, 100, 1e6):
        components.metrics.attempt_finished(AttemptStatus.COMPLETED, seconds=seconds)
    samples = scrape(client)["gpuqueue_attempt_duration_seconds"].samples
    buckets = {s.labels["le"]: s.value for s in samples if s.name.endswith("_bucket")}
    assert buckets == {
        "1": 2,  # A bound belongs to its bucket.
        "5": 3,
        "15": 3,
        "60": 3,
        "300": 4,
        "900": 4,
        "3600": 4,
        "10800": 4,
        "21600": 4,
        "43200": 4,
        "86400": 4,
        "+Inf": 5,
    }
    assert len(buckets) == len(SLOW) + 1
    totals = {s.name.rpartition("_")[2]: s.value for s in samples if "le" not in s.labels}
    assert totals == {"count": 5, "sum": 1000103.0}


def test_what_is_unknown_is_missing(
    client: TestClient, components: Components, provider: FakeHardwareProvider, clock: Any
) -> None:
    assert "gpuqueue_oldest_waiting_job_age_seconds" not in scrape(client)
    assert "gpuqueue_scheduler_last_success_age_seconds" not in scrape(client)
    provider.add_gpu("GPU-a", used_memory_mb=1000)
    components.telemetry.collect_once()
    found = scrape(client)
    assert "gpuqueue_gpu_power_watts" not in found
    assert values(found["gpuqueue_gpu_up"], "gpu") == {("GPU-a",): 1}
    clock.advance(6)
    # An old value would look like a new one.
    found = scrape(client)
    assert "gpuqueue_gpu_memory_used_bytes" not in found
    assert values(found["gpuqueue_gpu_up"], "gpu") == {("GPU-a",): 0}
    assert values(found["gpuqueue_gpu_memory_total_bytes"], "gpu") == {("GPU-a",): 24576 * 1024**2}


def test_labels_are_escaped() -> None:
    out = Exposition()
    text = 'a "quoted" \\ back\nslash'
    out.add("x", "gauge", "Help.", [({"name": text}, 1), ({"name": "b"}, None)])
    (family,) = text_string_to_metric_families(out.render())
    assert [(sample.labels, sample.value) for sample in family.samples] == [({"name": text}, 1)]


@pytest.fixture
def ticking() -> tuple[list[float], RuntimeMetrics]:
    now = [100.0]
    return now, RuntimeMetrics(monotonic=lambda: now[0])


def test_a_stuck_scheduler_is_unhealthy(
    components: Components, ticking: tuple[list[float], RuntimeMetrics]
) -> None:
    now, metrics = ticking
    app = create_app(replace(components, metrics=metrics), api_key=None)
    client = TestClient(app, base_url="http://127.0.0.1")

    def health() -> tuple[int, str, str]:
        response = client.get("/api/v1/health")
        body = response.json()
        return response.status_code, body["status"], body["components"]["scheduler"]["status"]

    assert health() == (200, "ok", "unknown")
    metrics.scheduler_started()
    assert health() == (200, "ok", "ok")
    now[0] += 61  # Its very first cycle never ended.
    assert health() == (503, "error", "error")
    metrics.scheduler_cycle(1, failed=True)
    assert health() == (503, "error", "error")
    metrics.scheduler_cycle(1, failed=False)
    assert health() == (200, "ok", "ok")


@pytest.mark.parametrize("file", ["gpuqueue-alerts.yml", "grafana-dashboard.json"])
def test_monitoring_files_use_metrics_that_exist(file: str) -> None:
    text = (Path(__file__).parents[2] / "deploy" / "monitoring" / file).read_text()
    exposed = {
        name + suffix
        for name, (kind, _) in EXPECTED.items()
        for suffix in {"counter": ["_total"], "gauge": [""]}.get(kind, ["_bucket", "_count"])
    }
    used = set(re.findall(r"gpuqueue_[a-z_]+", text)) - {"gpuqueue_key"}
    assert len(used) > 5
    assert used <= exposed
