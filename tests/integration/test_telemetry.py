import threading
from typing import Any

import pytest

from gpuqueue.api.schemas.gpus import GPUResponse
from gpuqueue.config import GPUConfig
from gpuqueue.core import GPUManager
from gpuqueue.database import Database
from gpuqueue.exceptions import ConfigurationError, DatabaseError
from gpuqueue.hardware import create_provider
from gpuqueue.hardware.discovery import DeviceRegistry
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.hardware.models import DiscoveryResult
from gpuqueue.hardware.nvidia import NvidiaNVMLProvider
from gpuqueue.telemetry import Freshness, TelemetryCollector


def response(database: Database, telemetry: TelemetryCollector, uuid: str) -> dict[str, Any]:
    detail = GPUManager(database).get(uuid)
    return GPUResponse.build(detail, telemetry.state()).model_dump(mode="json")


def test_configuration_cannot_select_the_fake_provider() -> None:
    assert isinstance(create_provider(GPUConfig()), NvidiaNVMLProvider)
    with pytest.raises(ConfigurationError, match="there is no 'fake'"):
        create_provider(GPUConfig(backend="fake"))


def test_freshness_expires(
    telemetry: TelemetryCollector, provider: FakeHardwareProvider, clock: Any
) -> None:
    assert telemetry.state().freshness is Freshness.NONE
    provider.add_gpu("GPU-a")
    snapshot = telemetry.collect_once()
    clock.advance(5)
    assert telemetry.state().freshness is Freshness.FRESH
    clock.advance(0.1)
    assert telemetry.state().freshness is Freshness.STALE
    assert telemetry.state().snapshot is snapshot
    telemetry.collect_once()
    assert telemetry.state().freshness is Freshness.FRESH


def test_a_slow_cycle_is_aged_from_its_start(
    telemetry: TelemetryCollector,
    provider: FakeHardwareProvider,
    clock: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def slow() -> DiscoveryResult:
        clock.advance(6)
        return DiscoveryResult(())

    monkeypatch.setattr(provider, "discover", slow)
    telemetry.collect_once()
    assert telemetry.state().freshness is Freshness.STALE


def test_backend_loss_discards_old_readings_and_recovery_rediscovers(
    telemetry: TelemetryCollector, provider: FakeHardwareProvider
) -> None:
    provider.add_gpu("GPU-a")
    telemetry.collect_once()
    provider.unavailable_reason = "driver unloaded"
    lost = telemetry.collect_once()
    assert (lost.backend_error, lost.devices) == ("driver unloaded", ())

    provider.unavailable_reason = None
    provider.add_gpu("GPU-b")
    assert [d.device.uuid for d in telemetry.collect_once().devices] == ["GPU-a", "GPU-b"]


def test_one_unreadable_gpu_is_explicit_and_isolated(
    telemetry: TelemetryCollector, provider: FakeHardwareProvider
) -> None:
    provider.add_gpu("GPU-a")
    provider.add_gpu("GPU-b")
    provider.failing_devices.add("GPU-a")
    bad, good = telemetry.collect_once().devices
    assert bad.metrics is None
    assert bad.error == "GPU 'GPU-a' cannot be read."
    assert good.metrics is not None


def test_devices_are_recorded_on_change_and_refreshed_periodically(
    database: Database, telemetry: TelemetryCollector, provider: FakeHardwareProvider, clock: Any
) -> None:
    provider.add_gpu("GPU-a")
    telemetry.collect_once()
    start = clock.utc()

    def last_seen() -> Any:
        with database.read() as uow:
            return uow.gpus.get("GPU-a").last_seen_at

    clock.advance(59)
    telemetry.collect_once()
    assert last_seen() == start
    clock.advance(1)
    telemetry.collect_once()
    assert last_seen() == clock.utc()

    clock.advance(2)
    provider.add_gpu("GPU-b")
    telemetry.collect_once()
    assert last_seen() == clock.utc()
    del provider.devices["GPU-a"]
    telemetry.collect_once()
    with database.read() as uow:
        assert len(uow.gpus.list()) == 2


def test_database_failure_does_not_stop_telemetry_and_is_retried(
    database: Database,
    telemetry: TelemetryCollector,
    provider: FakeHardwareProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken() -> Any:
        raise DatabaseError("disk full")

    provider.add_gpu("GPU-a")
    with monkeypatch.context() as patch:
        patch.setattr(database, "write", broken)
        telemetry.collect_once()
    assert telemetry.state().freshness is Freshness.FRESH
    telemetry.collect_once()
    with database.read() as uow:
        assert uow.gpus.get("GPU-a").uuid == "GPU-a"


def test_api_schema_distinguishes_every_telemetry_state(
    database: Database, telemetry: TelemetryCollector, provider: FakeHardwareProvider, clock: Any
) -> None:
    provider.add_gpu("GPU-a", used_memory_mb=1000)
    telemetry.collect_once()
    body = response(database, telemetry, "GPU-a")
    assert body["telemetry"]["status"] == "ok"
    assert body["telemetry"]["metrics"]["free_memory_mb"] == 23576
    assert body["telemetry"]["metrics"]["temperature_celsius"] is None

    clock.advance(10)
    assert response(database, telemetry, "GPU-a")["telemetry"]["status"] == "stale"

    provider.failing_devices.add("GPU-a")
    telemetry.collect_once()
    unreadable = response(database, telemetry, "GPU-a")["telemetry"]
    assert unreadable["status"] == "unavailable"
    assert unreadable["metrics"] is None
    assert "cannot be read" in unreadable["detail"]

    provider.devices.clear()
    telemetry.collect_once()
    assert "not currently detected" in response(database, telemetry, "GPU-a")["telemetry"]["detail"]

    provider.unavailable_reason = "No driver."
    telemetry.collect_once()
    assert response(database, telemetry, "GPU-a")["telemetry"]["detail"] == "No driver."


class SignallingProvider(FakeHardwareProvider):
    """Crashes in the first cycle, then reports when the second is reached."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.survived = threading.Event()

    def discover(self) -> DiscoveryResult:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("bug in provider")
        self.survived.set()
        return super().discover()


def test_thread_survives_an_unexpected_error_and_stops_cleanly(database: Database) -> None:
    provider = SignallingProvider()
    collector = TelemetryCollector(
        provider, DeviceRegistry(database), GPUConfig(telemetry_interval_seconds=0.01)
    )
    collector.stop()  # Nothing to stop yet.
    collector.start()
    with pytest.raises(RuntimeError, match="already running"):
        collector.start()
    assert provider.survived.wait(5)
    collector.stop()
    assert provider.closed


def test_readers_are_not_blocked_by_a_hung_driver(database: Database) -> None:
    entered, release = threading.Event(), threading.Event()

    class HungProvider(FakeHardwareProvider):
        def discover(self) -> DiscoveryResult:
            entered.set()
            release.wait(10)
            return super().discover()

    provider = HungProvider()
    collector = TelemetryCollector(provider, DeviceRegistry(database), GPUConfig())
    collector.start()
    assert entered.wait(5)
    assert collector.state().freshness is Freshness.NONE
    collector.stop(timeout_seconds=0.01)
    assert not provider.closed
    release.set()
    collector.stop()
    assert provider.closed


def test_whatever_a_backend_does_is_reported(
    telemetry: TelemetryCollector,
    provider: FakeHardwareProvider,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backend can be a plugin."""
    provider.add_gpu("GPU-a")
    for bad in ("0", "GPU-", "GPU-a b", "GPU-" + "x" * 93):
        provider.add_gpu(bad)
    snapshot = telemetry.collect_once()
    assert [item.device.uuid for item in snapshot.devices] == ["GPU-a"]
    assert len(snapshot.problems) == 4
    assert "invalid UUID '0'" in snapshot.problems[0]
    assert [detail.device.uuid for detail in GPUManager(database).list()] == ["GPU-a"]

    def crash() -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(provider, "discover", crash)
    snapshot = telemetry.collect_once()
    assert snapshot.devices == ()
    assert snapshot.backend_error == "The GPU backend failed unexpectedly: RuntimeError: bug"
