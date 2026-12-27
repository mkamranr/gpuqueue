"""NVIDIA GPUs through NVML."""

import math
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

import pynvml

from gpuqueue.exceptions import HardwareError, HardwareUnavailableError
from gpuqueue.hardware.base import cuda_environment
from gpuqueue.hardware.models import DiscoveredGPU, DiscoveryResult, GPUMetrics

_BYTES_PER_MB: Final = 1024 * 1024

# Errors meaning the device or driver is gone, as opposed to one reading being unavailable.
_DEVICE_FAILURES: Final = frozenset(
    {
        pynvml.NVML_ERROR_UNINITIALIZED,
        pynvml.NVML_ERROR_NOT_FOUND,
        pynvml.NVML_ERROR_DRIVER_NOT_LOADED,
        pynvml.NVML_ERROR_GPU_IS_LOST,
        pynvml.NVML_ERROR_RESET_REQUIRED,
        pynvml.NVML_ERROR_LIB_RM_VERSION_MISMATCH,
        pynvml.NVML_ERROR_GPU_NOT_FOUND,
    }
)


def _compute_processes(nvml: Any, handle: Any) -> Any:
    try:
        return nvml.nvmlDeviceGetComputeRunningProcesses(handle)
    except pynvml.NVMLLibraryMismatchError:
        # The driver is older than the current form of this call. Not an ``NVMLError``.
        return nvml.nvmlDeviceGetComputeRunningProcesses_v2(handle)


class NvidiaNVMLProvider:
    """Reads GPUs with NVML. Not thread-safe: use it from one thread.

    NVML fixes its view of the hardware when it is initialised, so recovering from a failure means
    starting a new session. That can be slow, so a partly working session is replaced at most once
    per ``reset_interval_seconds``.
    """

    def __init__(
        self,
        *,
        nvml: Any = pynvml,
        reset_interval_seconds: float = 30,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._nvml = nvml
        self._reset_interval = reset_interval_seconds
        self._monotonic = monotonic
        self._session_started: float | None = None
        self._suspect = False

    def discover(self) -> DiscoveryResult:
        self._ensure_session()
        try:
            count = self._nvml.nvmlDeviceGetCount()
        except pynvml.NVMLError as exc:
            self.close()
            raise HardwareUnavailableError(f"NVML cannot list GPUs: {exc}.") from exc

        devices: list[DiscoveredGPU] = []
        problems: list[str] = []
        for index in range(count):
            try:
                devices.append(self._identify(index))
            except pynvml.NVMLError as exc:
                problems.append(f"GPU at index {index} cannot be identified: {exc}.")
        if problems:
            self._suspect = True
        return DiscoveryResult(tuple(devices), self._driver_version(), tuple(problems))

    def get_metrics(self, device_uuid: str) -> GPUMetrics:
        if self._session_started is None:
            raise HardwareUnavailableError("NVML is not initialised.")
        nvml = self._nvml
        try:
            handle = nvml.nvmlDeviceGetHandleByUUID(device_uuid)
            memory = self._optional(lambda: nvml.nvmlDeviceGetMemoryInfo(handle))
            utilization = self._optional(lambda: nvml.nvmlDeviceGetUtilizationRates(handle))
            temperature = self._optional(
                lambda: nvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)
            )
            processes = self._optional(lambda: _compute_processes(nvml, handle))
            milliwatts = self._optional(lambda: nvml.nvmlDeviceGetPowerUsage(handle))
        except pynvml.NVMLError as exc:
            self._suspect = True
            raise HardwareError(f"GPU '{device_uuid}' cannot be read: {exc}.") from exc
        return GPUMetrics(
            # Round against admission: never report more free memory than there is.
            used_memory_mb=None if memory is None else math.ceil(memory.used / _BYTES_PER_MB),
            free_memory_mb=None if memory is None else memory.free // _BYTES_PER_MB,
            gpu_utilization_percent=None if utilization is None else utilization.gpu,
            memory_utilization_percent=None if utilization is None else utilization.memory,
            temperature_celsius=temperature,
            power_watts=None if milliwatts is None else milliwatts / 1000,
            process_memory_mb=None
            if processes is None
            else {
                item.pid: math.ceil(item.usedGpuMemory / _BYTES_PER_MB)
                for item in processes
                if item.usedGpuMemory is not None
            },
        )

    def job_environment(self, gpu_uuids: Sequence[str]) -> Mapping[str, str]:
        return cuda_environment(gpu_uuids)

    def close(self) -> None:
        if self._session_started is None:
            return
        self._session_started = None
        self._suspect = False
        # A session broken enough to replace may also refuse to shut down; it is abandoned anyway.
        self._ignore_errors(self._nvml.nvmlShutdown)

    def _ensure_session(self) -> None:
        now = self._monotonic()
        if (
            self._suspect
            and self._session_started is not None
            and now - self._session_started >= self._reset_interval
        ):
            self.close()
        if self._session_started is not None:
            return
        try:
            self._nvml.nvmlInit()
        except pynvml.NVMLError as exc:
            raise HardwareUnavailableError(
                f"NVML is unavailable: {exc}. Check that the NVIDIA driver is installed and loaded."
            ) from exc
        self._session_started = now

    def _identify(self, index: int) -> DiscoveredGPU:
        handle = self._nvml.nvmlDeviceGetHandleByIndex(index)
        return DiscoveredGPU(
            uuid=self._nvml.nvmlDeviceGetUUID(handle),
            index=index,
            name=self._nvml.nvmlDeviceGetName(handle),
            total_memory_mb=self._nvml.nvmlDeviceGetMemoryInfo(handle).total // _BYTES_PER_MB,
        )

    def _driver_version(self) -> str | None:
        version: str | None = self._ignore_errors(self._nvml.nvmlSystemGetDriverVersion)
        return version

    @staticmethod
    def _optional(read: Callable[[], Any]) -> Any:
        """Return a reading, or ``None`` if this device does not provide it."""
        try:
            return read()
        except pynvml.NVMLError as exc:
            if exc.value in _DEVICE_FAILURES:
                raise
            return None

    @staticmethod
    def _ignore_errors(call: Callable[[], Any]) -> Any:
        try:
            return call()
        except pynvml.NVMLError:
            return None
