"""Hardware providers. Nothing outside this package may import a vendor library."""

from collections.abc import Mapping
from typing import Any, Final, cast

from gpuqueue.config import GPUConfig
from gpuqueue.extensions import HARDWARE_GROUP, Factory, create_from_plugin
from gpuqueue.hardware.base import HardwareProvider
from gpuqueue.hardware.none import NoHardwareProvider
from gpuqueue.hardware.nvidia import NvidiaNVMLProvider


def _without_options(kind: type[HardwareProvider]) -> Factory:
    def create(options: Mapping[str, Any]) -> HardwareProvider:
        if options:
            raise ValueError("it has none")
        return kind()

    return create


BUILTIN_BACKENDS: Final[dict[str, Factory]] = {
    "none": _without_options(NoHardwareProvider),
    "nvidia": _without_options(NvidiaNVMLProvider),
}


def create_provider(config: GPUConfig) -> HardwareProvider:
    return cast(
        HardwareProvider,
        create_from_plugin(
            HARDWARE_GROUP,
            config.backend,
            config.options,
            builtin=BUILTIN_BACKENDS,
            where="gpu.backend",
        ),
    )


__all__ = ["BUILTIN_BACKENDS", "HardwareProvider", "create_provider"]
