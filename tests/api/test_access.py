"""Named keys, what their roles allow, and the audit trail."""

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.domain import Role
from gpuqueue.exceptions import DatabaseError
from tests.api.support import JOBS, error, submit

KEY = "k" * 40
API = "/api/v1"

NEEDED: dict[str, Role] = {
    "GET /metrics": Role.MONITOR,
    "GET /identity": Role.MONITOR,
    "GET /version": Role.VIEWER,
    "GET /jobs": Role.VIEWER,
    "GET /jobs/{job_id}": Role.VIEWER,
    "GET /jobs/{job_id}/events": Role.VIEWER,
    "GET /jobs/{job_id}/logs": Role.VIEWER,
    "GET /estimates/memory": Role.VIEWER,
    "GET /queue": Role.VIEWER,
    "GET /gpus": Role.VIEWER,
    "GET /gpus/history": Role.VIEWER,
    "GET /gpus/{gpu_uuid}": Role.VIEWER,
    "GET /system/info": Role.VIEWER,
    "GET /system/metrics": Role.VIEWER,
    "GET /system/statistics": Role.VIEWER,
    "GET /workers": Role.VIEWER,
    "GET /workers/{name}": Role.VIEWER,
    "POST /jobs": Role.SUBMITTER,
    "POST /jobs/{job_id}/cancel": Role.SUBMITTER,
    "POST /jobs/{job_id}/retry": Role.SUBMITTER,
    "POST /jobs/{job_id}/pause": Role.SUBMITTER,
    "POST /jobs/{job_id}/resume": Role.SUBMITTER,
    "POST /gpus/{gpu_uuid}/enable": Role.ADMIN,
    "POST /gpus/{gpu_uuid}/disable": Role.ADMIN,
    "POST /workers": Role.ADMIN,
    "DELETE /workers/{name}": Role.ADMIN,
    "POST /workers/{name}/enable": Role.ADMIN,
    "POST /workers/{name}/disable": Role.ADMIN,
    "POST /workers/{name}/token": Role.ADMIN,
    "GET /keys": Role.ADMIN,
    "POST /keys": Role.ADMIN,
    "POST /keys/{name}/renew": Role.ADMIN,
    "DELETE /keys/{name}": Role.ADMIN,
    "GET /audit": Role.ADMIN,
}
BODIES: dict[str, Any] = {
    "POST /jobs": {"command": ["x"]},
    "POST /workers": {"name": "x"},
    "POST /keys": {"name": "x", "role": "viewer"},
}


@pytest.fixture
def app(components: Components) -> FastAPI:
    return create_app(components, api_key=KEY)


@pytest.fixture
def admin(app: FastAPI) -> TestClient:
    return TestClient(app, headers={"Authorization": f"Bearer {KEY}"})


def add_key(admin: TestClient, name: str, role: str, **options: Any) -> TestClient:
    """Create a key and return a client that uses it."""
    response = admin.post(f"{API}/keys", json={"name": name, "role": role, **options})
    assert response.status_code == 201, response.text
    secret = response.json()["secret"]
    assert secret.startswith("gqk_")
    assert len(secret) > 40
    return TestClient(admin.app, headers={"Authorization": f"Bearer {secret}"})


def test_what_each_role_allows(app: FastAPI, admin: TestClient) -> None:
    """Driven by the OpenAPI document, so that a new route must be considered here."""
    clients = {role: add_key(admin, role.value, role.value) for role in Role}
    operations = {
        f"{method.upper()} {path.removeprefix(API)}": (method, path)
        for path, methods in app.openapi()["paths"].items()
        for method, operation in methods.items()
        if operation.get("security") == [{"HTTPBearer": []}]
    }
    assert set(operations) == set(NEEDED)
    for name, (method, path) in operations.items():
        url = path.format(job_id="x", gpu_uuid="x", name="missing")
        for role, client in clients.items():
            response = client.request(method, url, json=BODIES.get(name))
            allowed = role.includes(NEEDED[name])
            assert (response.status_code != 403) is allowed, (name, role)
            assert response.status_code != 401
            if not allowed:
                message = error(response, 403, "FORBIDDEN")["message"]
                assert f"'{role.value}' has '{role.value}'" in message
        if name == "POST /keys":
            admin.delete(f"{API}/keys/x")


def test_submitters_change_only_their_own_jobs(admin: TestClient) -> None:
    alice, bob = (add_key(admin, name, "submitter") for name in ("alice", "bob"))
    job_id = submit(alice)
    assert bob.get(f"{JOBS}/{job_id}").json()["submitted_by"] == "alice"
    for action in ("pause", "resume", "cancel", "retry"):
        error(bob.post(f"{JOBS}/{job_id}/{action}"), 403, "FORBIDDEN")
    assert alice.post(f"{JOBS}/{job_id}/pause").status_code == 202
    assert admin.post(f"{JOBS}/{job_id}/resume").status_code == 202
    # A missing job looks the same to everybody.
    error(bob.post(f"{JOBS}/nope/cancel"), 404, "NOT_FOUND")

    main_job = submit(admin)
    assert admin.get(f"{JOBS}/{main_job}").json()["submitted_by"] == "main"
    error(alice.post(f"{JOBS}/{main_job}/cancel"), 403, "FORBIDDEN")


def test_jobs_from_before_belong_to_nobody(admin: TestClient, components: Components) -> None:
    from gpuqueue.domain import JobSpec

    spec = JobSpec.model_validate({"command": ["x"], "resources": {"vram_gb": 1}})
    job_id = components.jobs.submit(spec).id
    alice = add_key(admin, "alice", "submitter")
    error(alice.post(f"{JOBS}/{job_id}/cancel"), 403, "FORBIDDEN")
    assert admin.post(f"{JOBS}/{job_id}/cancel").status_code == 202


def test_life_of_a_key(admin: TestClient, components: Components, clock: Any) -> None:
    client = add_key(admin, "ci", "viewer", expires_in_days=2)
    assert client.get(f"{API}/identity").json() == {"name": "ci", "role": "viewer"}
    (listed,) = admin.get(f"{API}/keys").json()["items"]
    assert listed == {
        "name": "ci",
        "role": "viewer",
        "created_at": "2026-01-01T12:00:00Z",
        "expires_at": "2026-01-03T12:00:00Z",
        "last_used_at": "2026-01-01T12:00:00Z",
    }
    error(admin.post(f"{API}/keys", json={"name": "ci", "role": "admin"}), 409, "CONFLICT")
    clock.advance(2 * 86400)
    assert "'ci' has expired" in error(client.get(JOBS), 401, "UNAUTHORIZED")["message"]

    renewed = admin.post(f"{API}/keys/ci/renew").json()
    assert renewed["key"]["expires_at"] is None
    assert renewed["key"]["role"] == "viewer"
    fresh = TestClient(admin.app, headers={"Authorization": f"Bearer {renewed['secret']}"})
    assert fresh.get(JOBS).status_code == 200
    # The old one is now unknown, rather than expired.
    assert "valid API key" in error(client.get(JOBS), 401, "UNAUTHORIZED")["message"]

    assert admin.delete(f"{API}/keys/ci").status_code == 204
    error(fresh.get(JOBS), 401, "UNAUTHORIZED")
    error(admin.delete(f"{API}/keys/ci"), 404, "NOT_FOUND")
    error(admin.post(f"{API}/keys/ci/renew"), 404, "NOT_FOUND")


def test_keys_are_not_stored(admin: TestClient, components: Components) -> None:
    client = add_key(admin, "ci", "viewer")
    secret = client.headers["Authorization"].removeprefix("Bearer ")
    client.get(JOBS)
    with components.database.engine.connect() as connection:
        content = "\n".join(connection.connection.driver_connection.iterdump())  # type: ignore[union-attr]
    assert "'ci'" in content
    assert secret not in content


@pytest.mark.parametrize("name", ["", "main", "MAIN", "anonymous", "a b", "-a", "x" * 65, "a\n"])
def test_names_that_are_refused(admin: TestClient, name: str) -> None:
    response = admin.post(f"{API}/keys", json={"name": name, "role": "viewer"})
    error(response, 400, "INVALID_KEY")


@pytest.mark.parametrize("days", [0, -1, 4000, "nan"])
def test_expiry_is_checked(admin: TestClient, days: Any) -> None:
    body = {"name": "a", "role": "viewer", "expires_in_days": days}
    error(admin.post(f"{API}/keys", json=body), 422, "VALIDATION_ERROR")


def test_use_is_recorded_at_most_once_a_minute(
    admin: TestClient, components: Components, clock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = add_key(admin, "ci", "viewer")

    def last_used() -> str:
        used: str = admin.get(f"{API}/keys").json()["items"][0]["last_used_at"]
        return used

    client.get(JOBS)
    clock.advance(59)
    client.get(JOBS)
    assert last_used() == "2026-01-01T12:00:00Z"
    clock.advance(1)

    def locked() -> None:
        raise DatabaseError("database is locked")

    with monkeypatch.context() as patch:
        # It is only information, so failing to store it must not fail the request.
        patch.setattr(components.access._database, "write", locked)
        assert client.get(JOBS).status_code == 200
    clock.advance(60)
    client.get(JOBS)
    assert last_used() == "2026-01-01T12:02:00Z"


def test_audit(admin: TestClient, components: Components) -> None:
    alice = add_key(admin, "alice", "submitter")
    job_id = submit(alice)
    alice.post(f"{JOBS}/{job_id}/cancel", headers={"X-Request-ID": "my-id"})
    # Nothing was changed by these.
    alice.get(JOBS)
    error(alice.post(f"{JOBS}/{job_id}/cancel"), 409, "CONFLICT")
    error(alice.delete(f"{API}/keys/alice"), 403, "FORBIDDEN")
    admin.post(f"{API}/workers", json={"name": "box"})
    for action in ("disable", "enable", "token"):
        admin.post(f"{API}/workers/box/{action}")
    admin.delete(f"{API}/workers/box")
    admin.post(f"{API}/keys/alice/renew")
    admin.delete(f"{API}/keys/alice")

    page = admin.get(f"{API}/audit").json()
    seen = [(item["actor"], item["role"], item["action"], item["target"]) for item in page["items"]]
    assert seen[::-1] == [
        ("main", "admin", "key.add", "alice"),
        ("alice", "submitter", "job.submit", job_id),
        ("alice", "submitter", "job.cancel", job_id),
        ("main", "admin", "worker.add", "box"),
        ("main", "admin", "worker.disable", "box"),
        ("main", "admin", "worker.enable", "box"),
        ("main", "admin", "worker.renew_token", "box"),
        ("main", "admin", "worker.remove", "box"),
        ("main", "admin", "key.renew", "alice"),
        ("main", "admin", "key.remove", "alice"),
    ]
    assert page["pagination"]["total"] == 10

    def query(**parameters: Any) -> list[str]:
        items = admin.get(f"{API}/audit", params=parameters).json()["items"]
        return [item["action"] for item in items]

    assert query(actor="alice") == ["job.cancel", "job.submit"]
    assert query(action="job.submit") == ["job.submit"]
    assert query(target="box", limit=1, offset=1) == ["worker.renew_token"]
    (cancelled,) = admin.get(f"{API}/audit", params={"action": "job.cancel"}).json()["items"]
    assert cancelled["request_id"] == "my-id"


def test_gpu_changes_and_job_operations_are_audited(
    admin: TestClient, components: Components, provider: Any
) -> None:
    provider.add_gpu("GPU-a")
    components.telemetry.collect_once()
    job_id = submit(admin)
    for path in ("jobs/{}/pause", "jobs/{}/resume"):
        assert admin.post(f"{API}/{path.format(job_id)}").status_code == 202
    for action in ("disable", "enable"):
        assert admin.post(f"{API}/gpus/GPU-a/{action}").status_code == 200
    items = admin.get(f"{API}/audit").json()["items"]
    assert [(item["action"], item["target"]) for item in items][::-1] == [
        ("job.submit", job_id),
        ("job.pause", job_id),
        ("job.resume", job_id),
        ("gpu.disable", "GPU-a"),
        ("gpu.enable", "GPU-a"),
    ]


def test_a_change_stands_even_if_it_cannot_be_audited(
    admin: TestClient, components: Components, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked() -> None:
        raise DatabaseError("database is locked")

    class Broken:
        read = components.database.read
        write = staticmethod(locked)

    monkeypatch.setattr(components.access, "_database", Broken())
    job_id = submit(admin)
    assert components.jobs.get(job_id).job.submitted_by == "main"


def test_without_authentication_everybody_is_anonymous(components: Components) -> None:
    client = TestClient(create_app(components, api_key=None), base_url="http://127.0.0.1")
    assert client.get(f"{API}/identity").json() == {"name": "anonymous", "role": "admin"}
    job_id = submit(client)
    (item,) = client.get(f"{API}/audit").json()["items"]
    assert (item["actor"], item["target"]) == ("anonymous", job_id)
