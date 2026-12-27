"""Runs the real worker with a fake GPU, for tests that kill it. Configured by environment."""

import os
from unittest.mock import patch

from gpuqueue.cli.workers import app
from gpuqueue.hardware.fake import FakeHardwareProvider

if __name__ == "__main__":
    provider = FakeHardwareProvider()
    for uuid in os.environ["TEST_GPUS"].split(","):
        provider.add_gpu(uuid)
    with patch("gpuqueue.hardware.create_provider", return_value=provider):
        app(["run"])
