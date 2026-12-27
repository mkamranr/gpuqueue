"""The endpoint for Prometheus."""

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from fastapi import APIRouter, Depends, Response

from gpuqueue import __version__
from gpuqueue.api.auth import require_monitor
from gpuqueue.api.dependencies import ComponentsDependency
from gpuqueue.api.prometheus import CONTENT_TYPE, Exposition
from gpuqueue.api.schemas.common import DENIED
from gpuqueue.api.schemas.gpus import GPUResponse, TelemetryStatus
from gpuqueue.metrics import NOTIFICATION_RESULTS
from gpuqueue.workers import WorkerStatus

router = APIRouter(tags=["system"], dependencies=[Depends(require_monitor)], responses=DENIED)

_BYTES_PER_MB: Final = 1024 * 1024


@router.get(
    "/metrics",
    response_class=Response,
    responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}},
)
def get_metrics(components: ComponentsDependency) -> Response:
    """Return measurements in the text format of Prometheus. Keys of every role may read them."""
    out = Exposition()
    _add_daemon(out, components)
    _add_jobs(out, components)
    _add_gpus(out, components)
    _add_workers(out, components)
    return Response(out.render(), media_type=CONTENT_TYPE)


def _add_daemon(out: Exposition, components: ComponentsDependency) -> None:
    runtime = components.metrics.snapshot()
    settings = components.settings
    out.add(
        "gpuqueue_build_info",
        "gauge",
        "Always 1; the label is the daemon's version.",
        [({"version": __version__}, 1)],
    )
    out.add(
        "gpuqueue_start_time_seconds",
        "gauge",
        "When the daemon started. Counters begin at zero then.",
        [({}, runtime.started_at.timestamp())],
    )
    out.add_durations(
        "gpuqueue_scheduler_cycle_duration_seconds",
        "How long the scheduler took to consider all waiting jobs.",
        [({}, runtime.scheduler_cycles)],
    )
    out.add(
        "gpuqueue_scheduler_failed_cycles_total",
        "counter",
        "Cycles of the scheduler that ended with an error.",
        [({}, runtime.scheduler_failed_cycles)],
    )
    out.add(
        "gpuqueue_scheduler_last_success_age_seconds",
        "gauge",
        "Time since the scheduler last completed a cycle.",
        [({}, components.metrics.scheduler_silence())],
    )
    requests = runtime.requests
    out.add(
        "gpuqueue_http_requests_total",
        "counter",
        "Answered requests by route and status.",
        [
            ({"method": method, "route": route, "status": str(status)}, count)
            for (method, route, status), count in requests.items()
        ],
    )
    out.add_durations(
        "gpuqueue_http_request_duration_seconds",
        "Time taken to answer requests.",
        [
            ({"method": method, "route": route}, summary)
            for (method, route), summary in runtime.request_durations.items()
        ],
    )
    out.add(
        "gpuqueue_notifications_total",
        "counter",
        "Attempts to pass an event to a notifier, by result.",
        [
            ({"notifier": name, "result": result}, count)
            for name in settings.notifications
            # From zero on, because Prometheus does not notice an increase from nothing to one.
            for result in NOTIFICATION_RESULTS
            for count in [runtime.notifications.get((name, result), 0)]
        ],
    )
    out.add(
        "gpuqueue_database_size_bytes",
        "gauge",
        "Size of the database file.",
        [({}, _file_size(settings.database.path))],
    )
    out.add(
        "gpuqueue_disk_free_bytes",
        "gauge",
        "Free space where the daemon stores something.",
        [
            ({"used_for": "database"}, _free_space(settings.database.path.parent)),
            ({"used_for": "logs"}, _free_space(settings.execution.log_directory)),
        ],
    )


def _add_jobs(out: Exposition, components: ComponentsDependency) -> None:
    runtime = components.metrics.snapshot()
    oldest = components.jobs.oldest_waiting_since()
    out.add(
        "gpuqueue_jobs",
        "gauge",
        "Jobs by status, including finished ones.",
        [
            ({"status": status.value}, count)
            for status, count in components.jobs.count_by_status().items()
        ],
    )
    out.add(
        "gpuqueue_oldest_waiting_job_age_seconds",
        "gauge",
        "Time since the oldest job that waits for a GPU was submitted. Missing if none waits.",
        [({}, None if oldest is None else max((_now() - oldest).total_seconds(), 0))],
    )
    out.add(
        "gpuqueue_active_attempts",
        "gauge",
        "Attempts that the daemon looks after, on its own machine and on workers.",
        [({}, components.active_attempts())],
    )
    out.add(
        "gpuqueue_finished_attempts_total",
        "counter",
        "Attempts that ended, by status.",
        [({"status": status.value}, count) for status, count in runtime.finished_attempts.items()],
    )
    out.add_durations(
        "gpuqueue_scheduling_delay_seconds",
        "From submission to assignment of a GPU, for first attempts.",
        [({}, runtime.scheduling_delays)],
    )
    out.add_durations(
        "gpuqueue_attempt_duration_seconds",
        "How long attempts ran.",
        [({}, runtime.execution_durations)],
    )
    out.add(
        "gpuqueue_recovered_attempts_total",
        "counter",
        "Attempts left behind by an earlier daemon that were settled.",
        [({}, runtime.recovered_attempts)],
    )
    out.add(
        "gpuqueue_surviving_attempts",
        "gauge",
        "Attempts left behind by an earlier daemon whose processes still run.",
        [({}, runtime.surviving_attempts)],
    )


def _add_gpus(out: Exposition, components: ComponentsDependency) -> None:
    fleet = components.hub.fleet()
    gpus = [GPUResponse.build(detail, fleet) for detail in components.gpus.list()]

    def gauge(name: str, help_text: str, values: list[float | None]) -> None:
        samples = zip(({"gpu": gpu.uuid} for gpu in gpus), values, strict=True)
        out.add(f"gpuqueue_gpu_{name}", "gauge", help_text, samples)

    def measured(name: str, *, scale: float = 1) -> list[float | None]:
        """Return only what is current. An old value would look like a new one."""
        values: list[float | None] = []
        for gpu in gpus:
            current = gpu.telemetry.status is TelemetryStatus.OK
            value = getattr(gpu.telemetry.metrics, name) if current else None
            values.append(None if value is None else value * scale)
        return values

    out.add(
        "gpuqueue_gpu_info",
        "gauge",
        "Always 1; the labels describe the GPU. Its worker is `local` for the daemon's machine.",
        [
            (
                {
                    "gpu": gpu.uuid,
                    "index": str(gpu.index),
                    "name": gpu.name,
                    "worker": gpu.worker or "local",
                },
                1,
            )
            for gpu in gpus
        ],
    )
    gauge(
        "up",
        "Whether there is current telemetry of the GPU.",
        [gpu.telemetry.status is TelemetryStatus.OK for gpu in gpus],
    )
    gauge("enabled", "Whether jobs may be assigned to the GPU.", [gpu.enabled for gpu in gpus])
    gauge(
        "memory_total_bytes",
        "Memory of the GPU.",
        [gpu.total_memory_mb * _BYTES_PER_MB for gpu in gpus],
    )
    gauge(
        "memory_used_bytes",
        "Memory in use, by any program.",
        measured("used_memory_mb", scale=_BYTES_PER_MB),
    )
    gauge(
        "memory_free_bytes",
        "Memory not in use.",
        measured("free_memory_mb", scale=_BYTES_PER_MB),
    )
    gauge(
        "memory_reserved_bytes",
        "What the jobs on the GPU declared. Leaves out jobs of unknown size.",
        [gpu.reservations.declared_memory_mb * _BYTES_PER_MB for gpu in gpus],
    )
    gauge("jobs", "Jobs that hold the GPU.", [gpu.reservations.count for gpu in gpus])
    gauge(
        "utilization_ratio",
        "Share of the time in which the GPU was busy, from 0 to 1.",
        measured("gpu_utilization_percent", scale=0.01),
    )
    gauge("temperature_celsius", "Temperature.", measured("temperature_celsius"))
    gauge("power_watts", "Power draw.", measured("power_watts"))


def _add_workers(out: Exposition, components: ComponentsDependency) -> None:
    workers = components.workers.list()
    out.add(
        "gpuqueue_worker_up",
        "gauge",
        "Whether the worker is connected.",
        [({"worker": item.worker.name}, item.status is WorkerStatus.ONLINE) for item in workers],
    )
    out.add(
        "gpuqueue_worker_enabled",
        "gauge",
        "Whether jobs may be assigned to the worker.",
        [({"worker": item.worker.name}, item.worker.enabled) for item in workers],
    )
    out.add(
        "gpuqueue_worker_active_attempts",
        "gauge",
        "Jobs assigned to the worker.",
        [({"worker": item.worker.name}, item.active_attempts) for item in workers],
    )


def _now() -> datetime:
    return datetime.now(UTC)


def _file_size(path: Path) -> int | None:
    try:
        return os.stat(path).st_size
    except OSError:
        return None


def _free_space(directory: Path) -> int | None:
    try:
        return shutil.disk_usage(directory).free
    except OSError:
        return None  # It may not exist yet.
