import socket
import threading
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
import uvicorn

from gpuqueue.config import Settings
from gpuqueue.daemon import build_app
from gpuqueue.database import Database
from gpuqueue.hardware.fake import FakeHardwareProvider
from tests.integration.support import KEY


@pytest.fixture
def gpu_uuids() -> tuple[str, ...]:
    """The fake GPUs of ``endpoint``. A module can override this."""
    return ("GPU-a",)


@pytest.fixture
def endpoint(database: Database, tmp_path: Path, gpu_uuids: tuple[str, ...]) -> Iterator[str]:
    """Run a daemon with fake GPUs and return its address."""
    with closing(socket.create_server(("127.0.0.1", 0))) as listener:
        port = listener.getsockname()[1]
        settings = Settings.model_validate(
            {
                "server": {"port": port},
                "gpu": {"telemetry_interval_seconds": 0.05},
                "scheduler": {"interval_ms": 20},
                "execution": {
                    "log_directory": str(tmp_path / "logs"),
                    "retry_backoff_seconds": 0.1,
                },
            }
        )
        provider = FakeHardwareProvider()
        for uuid in gpu_uuids:
            provider.add_gpu(uuid)
        app = build_app(settings, database, provider=provider, api_key=KEY)
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, ws="none"))
        thread = threading.Thread(target=server.run, args=([listener],))
        thread.start()
        try:
            # The socket already accepts connections, so clients simply wait for the server.
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(20)
            assert not thread.is_alive()
