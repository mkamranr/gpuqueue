import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from gpuqueue.api.dependencies import Components
from gpuqueue.config import DatabaseConfig, ExecutionConfig, GPUConfig, SchedulerConfig, Settings
from gpuqueue.core import (
    AccessManager,
    GPUManager,
    JobManager,
    ProgressTokens,
    QueueView,
    ResourceManager,
    StatisticsReader,
)
from gpuqueue.database import Database
from gpuqueue.execution import LogStore
from gpuqueue.hardware.discovery import DeviceRegistry
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.metrics import RuntimeMetrics
from gpuqueue.telemetry import TelemetryCollector
from gpuqueue.workers import WorkerHub, WorkerManager
from tests.execution.bench import Bench

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _isolated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests away from the developer's own configuration and data."""
    for name in list(os.environ):
        if name.startswith("GPUQUEUE_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


@pytest.fixture
def now() -> datetime:
    return NOW


@pytest.fixture
def database_config(tmp_path: Path) -> DatabaseConfig:
    return DatabaseConfig(url=f"sqlite:///{tmp_path}/data/gpuqueue.db")


@pytest.fixture
def database(database_config: DatabaseConfig) -> Iterator[Database]:
    database = Database(database_config)
    database.migrate()
    yield database
    database.dispose()


class ManualClock:
    """A clock that only moves when told to."""

    def __init__(self) -> None:
        self.elapsed = 1000.0

    def advance(self, seconds: float) -> None:
        self.elapsed += seconds

    def monotonic(self) -> float:
        return self.elapsed

    def utc(self) -> datetime:
        return NOW + timedelta(seconds=self.elapsed - 1000)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock()


@pytest.fixture
def provider() -> FakeHardwareProvider:
    return FakeHardwareProvider()


@pytest.fixture
def telemetry(
    database: Database, provider: FakeHardwareProvider, clock: ManualClock
) -> TelemetryCollector:
    """A collector that is not running; tests drive it with ``collect_once``."""
    return TelemetryCollector(
        provider,
        DeviceRegistry(database, monotonic=clock.monotonic),
        GPUConfig(),
        clock=clock.utc,
        monotonic=clock.monotonic,
    )


@pytest.fixture
def progress_tokens() -> ProgressTokens:
    return ProgressTokens()


@pytest.fixture
def job_manager(
    database: Database, clock: ManualClock, progress_tokens: ProgressTokens
) -> JobManager:
    return JobManager(
        database,
        execution=ExecutionConfig(),
        gpu=GPUConfig(),
        progress_tokens=progress_tokens,
        clock=clock.utc,
    )


@pytest.fixture
def components(
    database: Database,
    telemetry: TelemetryCollector,
    job_manager: JobManager,
    clock: ManualClock,
    progress_tokens: ProgressTokens,
    tmp_path: Path,
) -> Components:
    """What the API runs on, without any background activity."""
    logs = LogStore(tmp_path / "logs", max_bytes=1000)
    hub = WorkerHub(
        database,
        settings=Settings(),
        logs=logs,
        progress_tokens=progress_tokens,
        local_telemetry=telemetry.state,
        clock=clock.utc,
        monotonic=clock.monotonic,
    )
    return Components(
        settings=Settings(),
        database=database,
        telemetry=telemetry,
        jobs=job_manager,
        gpus=GPUManager(database),
        queue=QueueView(
            database,
            telemetry=telemetry.state,
            resources=ResourceManager(GPUConfig()),
            config=SchedulerConfig(),
            clock=clock.utc,
        ),
        statistics=StatisticsReader(database, clock=clock.utc),
        logs=logs,
        metrics=RuntimeMetrics(started_at=NOW),
        active_attempts=lambda: 0,
        hub=hub,
        workers=WorkerManager(database, hub, clock=clock.utc),
        access=AccessManager(database, clock=clock.utc),
    )


@pytest.fixture
def bench(database: Database, tmp_path: Path) -> Iterator[Bench]:
    directory = tmp_path / "work"
    directory.mkdir()
    bench = Bench(database, directory)
    yield bench
    bench.close()
