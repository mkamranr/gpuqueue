"""The dashboard's files, and its description of the API."""

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.config import ServerConfig, Settings
from gpuqueue.domain import JobStatus

TYPES = Path(__file__).parents[2] / "frontend" / "src" / "types.ts"


@pytest.fixture
def client(components: Components) -> TestClient:
    return TestClient(create_app(components, api_key="k" * 40))


def test_page_is_public_and_locked_down(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert page.headers["Cache-Control"] == "no-cache"
    files = re.findall(r'(?:src|href)="(/assets/[^"]+)"', page.text)
    assert {Path(name).suffix for name in files} == {".js", ".css", ".svg"}
    assert "<style" not in page.text
    for response in (page, *(client.get(name) for name in files)):
        assert response.status_code == 200, response.url
        policy = response.headers["Content-Security-Policy"]
        assert "default-src 'none'" in policy
        assert "frame-ancestors 'none'" in policy
        assert "unsafe" not in policy
        assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "immutable" in client.get(files[0]).headers["Cache-Control"]


@pytest.mark.parametrize("path", ["/assets/none.js", "/assets/../index.html", "/assets/%2e%2e/x"])
def test_nothing_else_is_served(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


def test_it_can_be_turned_off(components: Components) -> None:
    object.__setattr__(
        components, "settings", Settings(server=ServerConfig(dashboard_enabled=False))
    )
    client = TestClient(create_app(components, api_key=None), base_url="http://127.0.0.1")
    assert client.get("/").status_code == 404
    assert client.get("/api/v1/version").status_code == 200


def interfaces() -> dict[str, dict[str, bool]]:
    """Return the fields of each interface, and whether each may be null."""
    found: dict[str, dict[str, bool]] = {}
    pattern = r"export interface (\w+)(?: extends (\w+))? \{\n(.*?)\n\}"
    for name, parent, body in re.findall(pattern, TYPES.read_text(), re.DOTALL):
        fields = dict(found.get(parent, {}))
        for line in body.splitlines():
            field, kind = line.strip().rstrip(";").split(": ", 1)
            fields[field] = "null" in kind.split(" | ")
        found[name] = fields
    return found


def test_types_match_the_api(components: Components) -> None:
    schemas: dict[str, Any] = create_app(components, api_key=None).openapi()["components"][
        "schemas"
    ]
    described = interfaces()
    assert len(described) > 20
    for name, fields in described.items():
        properties = schemas[name]["properties"]
        for field, nullable in fields.items():
            kinds = properties[field].get("anyOf", [])
            assert nullable == ({"type": "null"} in kinds), f"{name}.{field}"


def test_statuses_match_the_api() -> None:
    union = TYPES.read_text().partition("export type JobStatus =")[2].partition(";")[0]
    assert set(re.findall(r'"(\w+)"', union)) == {status.value for status in JobStatus}
