"""Background telemetry collection."""

import re
import time
from collections.abc import Callable
from datetime import UTC, datetime

from gpuqueue.config import GPUConfig
from gpuqueue.constants import MAX_GPU_UUID_LENGTH
from gpuqueue.domain.resources import GPU_UUID_PATTERN
from gpuqueue.exceptions import DatabaseError, HardwareError, HardwareUnavailableError
from gpuqueue.hardware import HardwareProvider
from gpuqueue.hardware.discovery import DeviceRegistry
from gpuqueue.hardware.models import DiscoveredGPU
from gpuqueue.logging import get_logger
from gpuqueue.periodic import PeriodicThread
from gpuqueue.telemetry.history import TelemetryHistory
from gpuqueue.telemetry.snapshots import (
    DeviceSnapshot,
    Freshness,
    HardwareSnapshot,
    TelemetryState,
)

_log = get_logger("telemetry")


def _utc_now() -> datetime:
    return datetime.now(UTC)


class TelemetryCollector:
    """Samples hardware on its own thread and publishes immutable snapshots.

    Readers never wait for hardware. If a driver call hangs or a cycle crashes, no new snapshot
    appears and the last one becomes stale, which readers must treat as "unknown".
    """

    def __init__(
        self,
        provider: HardwareProvider,
        registry: DeviceRegistry,
        config: GPUConfig,
        *,
        on_sample: Callable[[HardwareSnapshot], None] | None = None,
        clock: Callable[[], datetime] = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._provider = provider
        self._registry = registry
        self._max_age = config.stale_telemetry_seconds
        self._on_sample = on_sample
        self._clock = clock
        self._monotonic = monotonic
        # Replaced as one object, so readers see either the old pair or the new one.
        self._latest: tuple[float, HardwareSnapshot] | None = None
        self.history = TelemetryHistory()
        self._thread = PeriodicThread(
            "telemetry",
            self.collect_once,
            interval_seconds=config.telemetry_interval_seconds,
            on_exit=provider.close,
        )

    def state(self) -> TelemetryState:
        latest = self._latest
        if latest is None:
            return TelemetryState(Freshness.NONE, None)
        started, snapshot = latest
        fresh = self._monotonic() - started <= self._max_age
        return TelemetryState(Freshness.FRESH if fresh else Freshness.STALE, snapshot)

    def sample_age(self) -> float | None:
        """Return the seconds since the latest snapshot was begun."""
        latest = self._latest
        return None if latest is None else max(self._monotonic() - latest[0], 0)

    def collect_once(self) -> HardwareSnapshot:
        """Run one cycle and publish the result. Not for use while the thread is running."""
        # Age counts from before the first reading, so a slow cycle cannot look recent.
        started, sampled_at = self._monotonic(), self._clock()
        snapshot = self._sample(sampled_at)
        self._log_changes(snapshot)
        try:
            # Written before publishing so that a device in a snapshot normally has a row.
            self._registry.sync(tuple(item.device for item in snapshot.devices), now=sampled_at)
        except DatabaseError as exc:
            _log.error("gpu.record_failed", error_code=exc.code, error=exc.message)
        self._latest = (started, snapshot)
        self.history.record(snapshot)
        if self._on_sample is not None:
            try:
                self._on_sample(snapshot)
            except Exception:
                # Scheduling depends on telemetry, and must not on what else is made of it.
                _log.exception("telemetry.listener_failed")
        return snapshot

    def start(self) -> None:
        self._thread.start()

    def stop(self, *, timeout_seconds: float = 5) -> None:
        """Stop the thread, which closes the provider. Safe to call repeatedly."""
        self._thread.stop(timeout_seconds=timeout_seconds)

    def _sample(self, sampled_at: datetime) -> HardwareSnapshot:
        try:
            discovery = self._provider.discover()
            usable = [item for item in discovery.devices if _is_valid(item.uuid)]
            return HardwareSnapshot(
                sampled_at=sampled_at,
                devices=tuple(self._read(device) for device in usable),
                driver_version=discovery.driver_version,
                problems=(
                    *discovery.problems,
                    *(
                        f"The backend reports a GPU with the invalid UUID '{item.uuid}'."
                        for item in discovery.devices
                        if item not in usable
                    ),
                ),
            )
        except HardwareUnavailableError as exc:
            return HardwareSnapshot(sampled_at=sampled_at, backend_error=exc.message)
        except Exception as exc:  # The provider can be a plugin, which may do anything.
            error = f"The GPU backend failed unexpectedly: {type(exc).__name__}: {exc}"
            return HardwareSnapshot(sampled_at=sampled_at, backend_error=error)

    def _read(self, device: DiscoveredGPU) -> DeviceSnapshot:
        try:
            return DeviceSnapshot(device, self._provider.get_metrics(device.uuid))
        except HardwareUnavailableError:
            raise
        except HardwareError as exc:
            return DeviceSnapshot(device, None, exc.message)

    def _log_changes(self, snapshot: HardwareSnapshot) -> None:
        """Log transitions only; a cycle runs every few seconds."""
        previous = self._latest[1] if self._latest else None
        if snapshot.backend_error is not None:
            if previous is None or previous.backend_error != snapshot.backend_error:
                _log.warning("gpu.backend_unavailable", error=snapshot.backend_error)
            return
        if previous is None or previous.backend_error is not None:
            _log.info("gpu.backend_available", driver_version=snapshot.driver_version)

        before = {item.device.uuid: item for item in previous.devices} if previous else {}
        after = {item.device.uuid: item for item in snapshot.devices}
        for uuid, item in after.items():
            old = before.get(uuid)
            if old is None or old.device != item.device:
                _log.info(
                    "gpu.discovered",
                    gpu_uuid=uuid,
                    index=item.device.index,
                    name=item.device.name,
                    total_memory_mb=item.device.total_memory_mb,
                )
            if item.error is not None and (old is None or old.error != item.error):
                _log.warning("gpu.unreadable", gpu_uuid=uuid, error=item.error)
            if item.error is None and old is not None and old.error is not None:
                _log.info("gpu.readable", gpu_uuid=uuid)
        for uuid in before.keys() - after.keys():
            _log.warning("gpu.disappeared", gpu_uuid=uuid)
        for problem in snapshot.problems:
            if previous is None or problem not in previous.problems:
                _log.warning("gpu.not_identified", error=problem)


def _is_valid(uuid: str) -> bool:
    return len(uuid) <= MAX_GPU_UUID_LENGTH and bool(re.fullmatch(GPU_UUID_PATTERN, uuid))
