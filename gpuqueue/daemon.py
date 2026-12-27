"""Assembling and running the daemon."""

import os
from collections.abc import Mapping

import uvicorn
from fastapi import FastAPI

from gpuqueue import __version__
from gpuqueue.api.app import create_app
from gpuqueue.api.auth import load_or_create_api_key
from gpuqueue.api.dependencies import Components
from gpuqueue.config import ServerConfig, Settings, is_loopback_host
from gpuqueue.constants import API_PREFIX
from gpuqueue.core import (
    AccessManager,
    GPUManager,
    JobManager,
    ProgressTokens,
    QueueView,
    ResourceManager,
    Scheduler,
    StatisticsReader,
)
from gpuqueue.database import Database
from gpuqueue.exceptions import GPUQueueError
from gpuqueue.execution import AttemptRecovery, LogJanitor, LogStore, ProcessExecutor, UsageRecorder
from gpuqueue.hardware import create_provider
from gpuqueue.hardware.base import HardwareProvider
from gpuqueue.hardware.discovery import DeviceRegistry
from gpuqueue.locks import exclusive_lock
from gpuqueue.logging import get_logger
from gpuqueue.metrics import RuntimeMetrics
from gpuqueue.notifications import NotificationSender, Notifier, create_notifier
from gpuqueue.telemetry import TelemetryCollector
from gpuqueue.workers import FleetDispatcher, WorkerHub, WorkerManager

_log = get_logger("daemon")


def build_app(
    settings: Settings,
    database: Database,
    *,
    provider: HardwareProvider,
    api_key: str | None,
    metrics: RuntimeMetrics | None = None,
    notifiers: Mapping[str, Notifier] | None = None,
) -> FastAPI:
    """Wire the components together. Nothing runs until the application starts."""
    metrics = metrics or RuntimeMetrics()
    progress_tokens = ProgressTokens.load(database)
    telemetry = TelemetryCollector(
        provider,
        DeviceRegistry(database),
        settings.gpu,
        on_sample=UsageRecorder(database).record,
    )
    logs = LogStore(
        settings.execution.log_directory,
        max_bytes=settings.execution.max_log_size_mb * 1024 * 1024,
    )
    recovery = AttemptRecovery(database, config=settings.execution, metrics=metrics)
    executor = ProcessExecutor(
        database,
        logs=logs,
        config=settings.execution,
        api_url=local_api_url(settings.server),
        progress_tokens=progress_tokens,
        allowed_working_dirs=settings.security.allowed_working_dirs,
        on_supervision_lost=recovery.watch,
        gpu_environment=provider.job_environment,
        metrics=metrics,
    )
    hub = WorkerHub(
        database,
        settings=settings,
        logs=logs,
        progress_tokens=progress_tokens,
        local_telemetry=telemetry.state,
        metrics=metrics,
    )
    dispatcher = FleetDispatcher(executor, hub)
    resources = ResourceManager(settings.gpu)
    scheduler = Scheduler(
        database,
        telemetry=hub.fleet,
        resources=resources,
        dispatcher=dispatcher,
        config=settings.scheduler,
        retry_delay=settings.execution.retry_delay,
        metrics=metrics,
    )
    components = Components(
        settings=settings,
        database=database,
        telemetry=telemetry,
        jobs=JobManager(
            database,
            execution=settings.execution,
            gpu=settings.gpu,
            quotas=settings.scheduler.quotas,
            default_worker=settings.default_worker,
            progress_tokens=progress_tokens,
            allowed_working_dirs=settings.security.allowed_working_dirs,
            on_cancelling=dispatcher.request_cancellation,
        ),
        gpus=GPUManager(database),
        queue=QueueView(
            database,
            telemetry=hub.fleet,
            resources=resources,
            config=settings.scheduler,
            hold=lambda: scheduler.hold,
        ),
        statistics=StatisticsReader(database),
        logs=logs,
        metrics=metrics,
        active_attempts=dispatcher.active_count,
        hub=hub,
        workers=WorkerManager(database, hub),
        access=AccessManager(database),
    )
    return create_app(
        components,
        api_key=api_key,
        # Earlier attempts are settled before anything is scheduled. Stopped in reverse: no new work
        # is scheduled while processes are being terminated.
        services=[
            # First, so that they also learn what the others do when they start and stop.
            *(
                NotificationSender(
                    name,
                    notifier,
                    settings.notifications[name],
                    database=database,
                    metrics=metrics,
                )
                for name, notifier in (notifiers or {}).items()
            ),
            recovery,
            LogJanitor(database, logs, retention_days=settings.execution.log_retention_days),
            telemetry,
            executor,
            hub,
            scheduler,
        ],
    )


def local_api_url(server: ServerConfig) -> str:
    """Return the API's base URL as seen by jobs on this machine."""
    return server.local_url + API_PREFIX


def run_daemon(settings: Settings) -> None:
    """Run in the foreground until signalled."""
    database = Database(settings.database)
    try:
        with exclusive_lock(settings.database.path):
            database.migrate()
            api_key = None
            if settings.security.authentication_enabled:
                api_key = load_or_create_api_key(settings.security.api_key_file)
            else:
                _log.warning("security.authentication_disabled")
            if not is_loopback_host(settings.server.host):
                _log.warning("security.remote_access_enabled", host=settings.server.host)

            if os.geteuid() == 0:
                _log.warning("security.running_as_root")

            app = build_app(
                settings,
                database,
                provider=create_provider(settings.gpu),
                api_key=api_key,
                notifiers={
                    name: create_notifier(name, config)
                    for name, config in settings.notifications.items()
                },
            )
            config = uvicorn.Config(
                app,
                host=settings.server.host,
                port=settings.server.port,
                log_config=None,
                # A client that never finishes its request must not delay the shutdown.
                timeout_graceful_shutdown=5,
            )
            # Bind first, so that a port conflict is found before any job is started.
            socket = config.bind_socket()
            _log.info(
                "daemon.starting",
                version=__version__,
                host=settings.server.host,
                port=settings.server.port,
            )
            server = uvicorn.Server(config)
            server.run(sockets=[socket])
            if not server.started:
                raise GPUQueueError("The daemon could not start; the log says why.")
    finally:
        database.dispose()
