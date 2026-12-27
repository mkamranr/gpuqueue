"""Runs the real daemon with a fake GPU, for tests that kill it. Configured by environment."""

from unittest.mock import patch

from gpuqueue.config import load_settings
from gpuqueue.daemon import run_daemon
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.logging import configure_logging

if __name__ == "__main__":
    settings = load_settings()
    configure_logging(settings.logging)
    provider = FakeHardwareProvider()
    provider.add_gpu("GPU-a")
    with patch("gpuqueue.daemon.create_provider", return_value=provider):
        run_daemon(settings)
