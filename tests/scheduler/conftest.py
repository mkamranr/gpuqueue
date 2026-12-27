from typing import Any

import pytest

from gpuqueue.core import JobManager
from gpuqueue.database import Database
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.telemetry import TelemetryCollector
from tests.scheduler.support import World


@pytest.fixture
def world(
    database: Database,
    telemetry: TelemetryCollector,
    provider: FakeHardwareProvider,
    job_manager: JobManager,
    clock: Any,
) -> World:
    return World(database, telemetry, provider, job_manager, clock)
