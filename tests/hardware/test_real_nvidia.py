"""Checks against real hardware. Run with ``uv run pytest -m nvidia -rs`` on a GPU host."""

import pytest

from gpuqueue.exceptions import HardwareUnavailableError
from gpuqueue.hardware.nvidia import NvidiaNVMLProvider

pytestmark = pytest.mark.nvidia


def test_real_gpus_are_discovered_and_readable() -> None:
    provider = NvidiaNVMLProvider()
    try:
        result = provider.discover()
    except HardwareUnavailableError as exc:
        pytest.skip(exc.message)
    if not result.devices:
        pytest.skip("NVML works but reports no GPUs")

    try:
        assert result.problems == ()
        assert result.driver_version
        assert len({device.uuid for device in result.devices}) == len(result.devices)
        for device in result.devices:
            assert device.uuid.startswith("GPU-")
            metrics = provider.get_metrics(device.uuid)
            print(f"driver {result.driver_version}: {device} {metrics}")
            assert metrics.free_memory_mb is not None
            assert metrics.used_memory_mb is not None
            assert 0 <= metrics.free_memory_mb <= device.total_memory_mb
            assert 0 <= metrics.used_memory_mb <= device.total_memory_mb
    finally:
        provider.close()
