import threading
from dataclasses import replace
from typing import Any

from fastapi.testclient import TestClient
from httpx2 import Response

from gpuqueue import __version__
from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.config import DatabaseConfig
from gpuqueue.database import Database
from gpuqueue.hardware.fake import FakeHardwareProvider
from gpuqueue.telemetry import TelemetryCollector


def get_health(components: Components) -> Response:
    return TestClient(create_app(components, api_key=None), base_url="http://127.0.0.1").get(
        "/api/v1/health"
    )


def gpu_health(components: Components) -> dict[str, Any]:
    response = get_health(components)
    # GPU trouble never makes the daemon itself unhealthy.
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    component: dict[str, Any] = response.json()["components"]["gpu_backend"]
    return component


def test_healthy(
    components: Components, telemetry: TelemetryCollector, provider: FakeHardwareProvider
) -> None:
    provider.add_gpu("GPU-a")
    telemetry.collect_once()
    response = get_health(components)

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": __version__,
        "components": {
            "database": {"status": "ok", "detail": None},
            "gpu_backend": {"status": "ok", "detail": None},
            "scheduler": {"status": "unknown", "detail": "It has not been started."},
        },
    }


def test_unmigrated_database_is_unhealthy(
    components: Components, database_config: DatabaseConfig
) -> None:
    empty = Database(DatabaseConfig(url=database_config.url + ".other"))
    response = get_health(replace(components, database=empty))
    empty.dispose()

    assert response.status_code == 503
    assert response.json()["status"] == "error"
    assert response.json()["components"]["database"]["status"] == "error"


def test_gpu_backend_states(
    components: Components,
    telemetry: TelemetryCollector,
    provider: FakeHardwareProvider,
    clock: Any,
) -> None:
    assert gpu_health(components)["status"] == "unknown"

    provider.unavailable_reason = "No driver."
    telemetry.collect_once()
    assert gpu_health(components) == {"status": "error", "detail": "No driver."}

    provider.unavailable_reason = None
    telemetry.collect_once()
    assert gpu_health(components) == {
        "status": "degraded",
        "detail": "No GPUs were found.",
    }

    provider.add_gpu("GPU-a")
    provider.failing_devices.add("GPU-a")
    telemetry.collect_once()
    assert gpu_health(components) == {
        "status": "degraded",
        "detail": "GPU 'GPU-a' cannot be read.",
    }

    provider.failing_devices.clear()
    telemetry.collect_once()
    assert gpu_health(components)["status"] == "ok"
    clock.advance(5.1)
    stale = gpu_health(components)
    assert stale["status"] == "error"
    assert "stale" in stale["detail"]


def test_telemetry_runs_with_the_application(
    components: Components, telemetry: TelemetryCollector, provider: FakeHardwareProvider
) -> None:
    def running() -> bool:
        return any(thread.name == "telemetry" for thread in threading.enumerate())

    with TestClient(
        create_app(components, api_key=None, services=[telemetry]), base_url="http://127.0.0.1"
    ) as client:
        assert running()
        assert client.get("/api/v1/health").status_code == 200
    assert not running()
    assert provider.closed
