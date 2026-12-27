"""The application's components, and dependencies that give routes access to them."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, cast

from fastapi import Depends, Request

from gpuqueue.config import Settings
from gpuqueue.core import AccessManager, GPUManager, JobManager, QueueView, StatisticsReader
from gpuqueue.database import Database
from gpuqueue.execution import LogStore
from gpuqueue.metrics import RuntimeMetrics
from gpuqueue.telemetry import TelemetryCollector
from gpuqueue.workers import WorkerHub, WorkerManager


@dataclass(frozen=True, slots=True, kw_only=True)
class Components:
    """What the API needs from the rest of the daemon."""

    settings: Settings
    database: Database
    telemetry: TelemetryCollector
    jobs: JobManager
    gpus: GPUManager
    queue: QueueView
    statistics: StatisticsReader
    logs: LogStore
    metrics: RuntimeMetrics
    active_attempts: Callable[[], int]
    hub: WorkerHub
    workers: WorkerManager
    access: AccessManager


def get_components(request: Request) -> Components:
    return cast(Components, request.app.state.components)


ComponentsDependency = Annotated[Components, Depends(get_components)]


def get_database(components: ComponentsDependency) -> Database:
    return components.database


def get_telemetry(components: ComponentsDependency) -> TelemetryCollector:
    return components.telemetry


def get_job_manager(components: ComponentsDependency) -> JobManager:
    return components.jobs


def get_gpu_manager(components: ComponentsDependency) -> GPUManager:
    return components.gpus


def get_log_store(components: ComponentsDependency) -> LogStore:
    return components.logs


def get_worker_hub(components: ComponentsDependency) -> WorkerHub:
    return components.hub


def get_worker_manager(components: ComponentsDependency) -> WorkerManager:
    return components.workers


def get_access_manager(components: ComponentsDependency) -> AccessManager:
    return components.access


AccessDependency = Annotated[AccessManager, Depends(get_access_manager)]
WorkerHubDependency = Annotated[WorkerHub, Depends(get_worker_hub)]
WorkerManagerDependency = Annotated[WorkerManager, Depends(get_worker_manager)]
DatabaseDependency = Annotated[Database, Depends(get_database)]
TelemetryDependency = Annotated[TelemetryCollector, Depends(get_telemetry)]
JobManagerDependency = Annotated[JobManager, Depends(get_job_manager)]
GPUManagerDependency = Annotated[GPUManager, Depends(get_gpu_manager)]
LogStoreDependency = Annotated[LogStore, Depends(get_log_store)]
