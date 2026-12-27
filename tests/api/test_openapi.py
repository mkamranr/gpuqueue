"""The published contract."""

from typing import Any

from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components


def test_contract(components: Components) -> None:
    document: dict[str, Any] = create_app(components, api_key="k" * 40).openapi()
    operations = {
        f"{method.upper()} {path.removeprefix('/api/v1')}": operation
        for path, methods in document["paths"].items()
        for method, operation in methods.items()
    }
    # Section 15 of the specification.
    assert set(operations) == {
        "POST /jobs",
        "GET /jobs",
        "GET /jobs/{job_id}",
        "POST /jobs/{job_id}/cancel",
        "POST /jobs/{job_id}/retry",
        "GET /jobs/{job_id}/logs",
        "GET /jobs/{job_id}/events",
        "POST /jobs/{job_id}/progress",
        "GET /gpus",
        "GET /gpus/{gpu_uuid}",
        "POST /gpus/{gpu_uuid}/enable",
        "POST /gpus/{gpu_uuid}/disable",
        "GET /health",
        "GET /version",
        "GET /system/info",
        "GET /system/metrics",
        # For the dashboard.
        "GET /queue",
        "GET /gpus/history",
        "GET /system/statistics",
    }
    for name, operation in operations.items():
        security = operation.get("security")
        if name == "GET /health":
            assert security is None
            continue
        scheme = "ProgressToken" if name.endswith("/progress") else "HTTPBearer"
        assert security == [{scheme: []}], name
        for status in ("401", *(["404"] if "{" in name and "progress" not in name else [])):
            schema = operation["responses"][status]["content"]["application/json"]["schema"]
            assert schema == {"$ref": "#/components/schemas/ErrorResponse"}, (name, status)
    # FastAPI's own validation error format must not be advertised.
    assert "HTTPValidationError" not in document["components"]["schemas"]
