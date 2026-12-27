"""Recording discovered devices in the database."""

import time
from collections.abc import Callable
from datetime import datetime

from gpuqueue.database import Database
from gpuqueue.hardware.models import DiscoveredGPU


class DeviceRegistry:
    """Keeps ``gpu_devices`` in step with observed hardware.

    Discovery runs every telemetry cycle, so unchanged devices are only written periodically, to
    refresh ``last_seen_at``. Devices that disappear keep their row: job history refers to it.
    """

    def __init__(
        self,
        database: Database,
        *,
        worker: str | None = None,
        refresh_interval_seconds: float = 60,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """``worker`` is the machine that has the devices, if not the daemon's own."""
        self._database = database
        self._worker = worker
        self._refresh_interval = refresh_interval_seconds
        self._monotonic = monotonic
        self._written: tuple[DiscoveredGPU, ...] = ()
        self._written_at = 0.0

    def sync(self, devices: tuple[DiscoveredGPU, ...], *, now: datetime) -> None:
        elapsed = self._monotonic() - self._written_at
        if not devices or (devices == self._written and elapsed < self._refresh_interval):
            return
        with self._database.write() as uow:
            for device in devices:
                uow.gpus.upsert(
                    uuid=device.uuid,
                    current_index=device.index,
                    name=device.name,
                    total_memory_mb=device.total_memory_mb,
                    now=now,
                    worker=self._worker,
                )
        self._written = devices
        self._written_at = self._monotonic()
