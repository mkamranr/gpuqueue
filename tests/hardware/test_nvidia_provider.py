"""Provider logic against a scripted NVML module. No GPU or driver is involved."""

from types import SimpleNamespace
from typing import Any

import pynvml
import pytest

from gpuqueue.exceptions import HardwareError, HardwareUnavailableError
from gpuqueue.hardware.models import DiscoveredGPU, GPUMetrics
from gpuqueue.hardware.nvidia import NvidiaNVMLProvider

GB = 1024**3


class ScriptedNVML:
    """Mimics the parts of ``pynvml`` in use; handles are simply device indices."""

    def __init__(self, gpus: int = 1) -> None:
        self.gpus = gpus
        self.errors: dict[tuple[str, int | None], int] = {}
        self.sessions = 0
        self.initialised = False
        self.free = 20 * GB
        self.old_driver = False

    def fail(self, function: str, code: int, handle: int | None = None) -> None:
        self.errors[function, handle] = code

    def _check(self, function: str, handle: int | None = None) -> None:
        if function != "nvmlInit" and not self.initialised:
            raise pynvml.NVMLError(pynvml.NVML_ERROR_UNINITIALIZED)
        for key in ((function, None), (function, handle)):
            if key in self.errors:
                raise pynvml.NVMLError(self.errors[key])

    def nvmlInit(self) -> None:
        self._check("nvmlInit")
        self.initialised = True
        self.sessions += 1

    def nvmlShutdown(self) -> None:
        self._check("nvmlShutdown")
        self.initialised = False

    def nvmlSystemGetDriverVersion(self) -> str:
        self._check("nvmlSystemGetDriverVersion")
        return "550.54"

    def nvmlDeviceGetCount(self) -> int:
        self._check("nvmlDeviceGetCount")
        return self.gpus

    def nvmlDeviceGetHandleByIndex(self, index: int) -> int:
        self._check("nvmlDeviceGetHandleByIndex", index)
        return index

    def nvmlDeviceGetHandleByUUID(self, uuid: str) -> int:
        index = int(uuid.removeprefix("GPU-"))
        self._check("nvmlDeviceGetHandleByUUID", index)
        return index

    def nvmlDeviceGetUUID(self, handle: int) -> str:
        self._check("nvmlDeviceGetUUID", handle)
        return f"GPU-{handle}"

    def nvmlDeviceGetName(self, handle: int) -> str:
        self._check("nvmlDeviceGetName", handle)
        return "NVIDIA Test"

    def nvmlDeviceGetMemoryInfo(self, handle: int) -> Any:
        self._check("nvmlDeviceGetMemoryInfo", handle)
        return SimpleNamespace(total=24 * GB, used=24 * GB - self.free, free=self.free)

    def nvmlDeviceGetComputeRunningProcesses(self, handle: int) -> Any:
        self._check("nvmlDeviceGetComputeRunningProcesses", handle)
        if self.old_driver:
            raise pynvml.NVMLLibraryMismatchError("Unversioned function called.")
        return self.nvmlDeviceGetComputeRunningProcesses_v2(handle)

    def nvmlDeviceGetComputeRunningProcesses_v2(self, handle: int) -> Any:
        self._check("nvmlDeviceGetComputeRunningProcesses_v2", handle)
        return [
            SimpleNamespace(pid=10, usedGpuMemory=3 * GB + 1),
            SimpleNamespace(pid=11, usedGpuMemory=None),  # As in some containers.
        ]

    def nvmlDeviceGetUtilizationRates(self, handle: int) -> Any:
        self._check("nvmlDeviceGetUtilizationRates", handle)
        return SimpleNamespace(gpu=70, memory=30)

    def nvmlDeviceGetTemperature(self, handle: int, sensor: int) -> int:
        self._check("nvmlDeviceGetTemperature", handle)
        assert sensor == pynvml.NVML_TEMPERATURE_GPU
        return 60

    def nvmlDeviceGetPowerUsage(self, handle: int) -> int:
        self._check("nvmlDeviceGetPowerUsage", handle)
        return 250_500


@pytest.fixture
def nvml() -> ScriptedNVML:
    return ScriptedNVML()


@pytest.fixture
def nvidia(nvml: ScriptedNVML, clock: Any) -> NvidiaNVMLProvider:
    return NvidiaNVMLProvider(nvml=nvml, reset_interval_seconds=30, monotonic=clock.monotonic)


def test_discovery_and_metrics(nvml: ScriptedNVML, nvidia: NvidiaNVMLProvider) -> None:
    result = nvidia.discover()
    assert result.devices == (DiscoveredGPU("GPU-0", 0, "NVIDIA Test", 24576),)
    assert result.driver_version == "550.54"
    assert result.problems == ()
    assert nvidia.get_metrics("GPU-0") == GPUMetrics(
        used_memory_mb=4096,
        free_memory_mb=20480,
        gpu_utilization_percent=70,
        memory_utilization_percent=30,
        temperature_celsius=60,
        power_watts=250.5,
        process_memory_mb={10: 3073},
    )


def test_free_memory_rounds_down_and_used_rounds_up(
    nvml: ScriptedNVML, nvidia: NvidiaNVMLProvider
) -> None:
    nvml.free = 20 * GB - 1
    nvidia.discover()
    metrics = nvidia.get_metrics("GPU-0")
    assert (metrics.free_memory_mb, metrics.used_memory_mb) == (20479, 4097)


@pytest.mark.parametrize(
    ("function", "missing"),
    [
        (
            "nvmlDeviceGetUtilizationRates",
            ["gpu_utilization_percent", "memory_utilization_percent"],
        ),
        ("nvmlDeviceGetTemperature", ["temperature_celsius"]),
        ("nvmlDeviceGetPowerUsage", ["power_watts"]),
        ("nvmlDeviceGetComputeRunningProcesses", ["process_memory_mb"]),
        ("nvmlDeviceGetMemoryInfo", ["used_memory_mb", "free_memory_mb"]),
    ],
)
def test_unsupported_readings_are_unknown_not_zero(
    nvml: ScriptedNVML, nvidia: NvidiaNVMLProvider, function: str, missing: list[str]
) -> None:
    nvidia.discover()
    nvml.fail(function, pynvml.NVML_ERROR_NOT_SUPPORTED)
    metrics = nvidia.get_metrics("GPU-0")
    values = {name: getattr(metrics, name) for name in GPUMetrics.__slots__}
    assert [name for name, value in values.items() if value is None] == missing


def test_lost_gpu_is_an_error_not_unknown_values(
    nvml: ScriptedNVML, nvidia: NvidiaNVMLProvider
) -> None:
    nvidia.discover()
    nvml.fail("nvmlDeviceGetPowerUsage", pynvml.NVML_ERROR_GPU_IS_LOST)
    with pytest.raises(HardwareError, match="GPU-0"):
        nvidia.get_metrics("GPU-0")


def test_metrics_before_discovery(nvidia: NvidiaNVMLProvider) -> None:
    with pytest.raises(HardwareUnavailableError):
        nvidia.get_metrics("GPU-0")


@pytest.mark.parametrize(
    "code", [pynvml.NVML_ERROR_LIBRARY_NOT_FOUND, pynvml.NVML_ERROR_DRIVER_NOT_LOADED]
)
def test_missing_driver_is_reported_then_recovers(
    nvml: ScriptedNVML, nvidia: NvidiaNVMLProvider, code: int
) -> None:
    nvml.fail("nvmlInit", code)
    with pytest.raises(HardwareUnavailableError, match="driver"):
        nvidia.discover()
    nvml.errors.clear()
    assert len(nvidia.discover().devices) == 1


def test_backend_failure_starts_a_new_session(
    nvml: ScriptedNVML, nvidia: NvidiaNVMLProvider
) -> None:
    nvidia.discover()
    nvml.fail("nvmlDeviceGetCount", pynvml.NVML_ERROR_UNKNOWN)
    nvml.fail("nvmlShutdown", pynvml.NVML_ERROR_UNKNOWN)
    with pytest.raises(HardwareUnavailableError):
        nvidia.discover()
    nvml.errors.clear()
    nvidia.discover()
    assert nvml.sessions == 2


def test_one_bad_gpu_does_not_hide_the_others(
    nvml: ScriptedNVML, nvidia: NvidiaNVMLProvider, clock: Any
) -> None:
    nvml.gpus = 3
    nvml.fail("nvmlDeviceGetHandleByIndex", pynvml.NVML_ERROR_GPU_IS_LOST, handle=1)
    result = nvidia.discover()
    assert [device.index for device in result.devices] == [0, 2]
    assert len(result.problems) == 1
    assert "index 1" in result.problems[0]

    # The session is replaced to look for a recovered GPU, but not on every cycle.
    clock.advance(29)
    nvidia.discover()
    assert nvml.sessions == 1
    nvml.errors.clear()
    clock.advance(1)
    assert len(nvidia.discover().devices) == 3
    assert nvml.sessions == 2


def test_healthy_session_is_kept(
    nvml: ScriptedNVML, nvidia: NvidiaNVMLProvider, clock: Any
) -> None:
    for _ in range(3):
        nvidia.discover()
        clock.advance(100)
    assert nvml.sessions == 1


def test_close_is_repeatable(nvml: ScriptedNVML, nvidia: NvidiaNVMLProvider) -> None:
    nvidia.close()
    nvidia.discover()
    nvidia.close()
    nvidia.close()
    assert not nvml.initialised


@pytest.mark.parametrize("has_older_call", [True, False])
def test_an_old_driver_costs_at_most_the_memory_of_processes(
    nvml: ScriptedNVML, nvidia: NvidiaNVMLProvider, has_older_call: bool
) -> None:
    """The library reports this with an exception that is not an ``NVMLError``."""
    nvidia.discover()
    nvml.old_driver = True
    if not has_older_call:
        nvml.fail("nvmlDeviceGetComputeRunningProcesses_v2", pynvml.NVML_ERROR_FUNCTION_NOT_FOUND)
    metrics = nvidia.get_metrics("GPU-0")
    assert metrics.free_memory_mb == 20 * 1024
    assert metrics.process_memory_mb == ({10: 3073} if has_older_call else None)
