"""What a plugin needs from GPUQueue.

This module is covered by the compatibility promise in docs/compatibility.md. Other modules, except
``gpuqueue.sdk`` and ``gpuqueue.integrations.job``, are not.
"""

from gpuqueue.exceptions import HardwareError, HardwareUnavailableError
from gpuqueue.hardware.base import HardwareProvider
from gpuqueue.hardware.models import DiscoveredGPU, DiscoveryResult, GPUMetrics
from gpuqueue.notifications.base import Notification, Notifier, UndeliverableError

__all__ = [
    "DiscoveredGPU",
    "DiscoveryResult",
    "GPUMetrics",
    "HardwareError",
    "HardwareProvider",
    "HardwareUnavailableError",
    "Notification",
    "Notifier",
    "UndeliverableError",
]
