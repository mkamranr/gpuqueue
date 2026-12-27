"""Retry, events, progress, and safe resubmission."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gpuqueue.api.app import create_app
from gpuqueue.api.dependencies import Components
from gpuqueue.core import JobLifecycle, ProgressTokens
from gpuqueue.domain import JobSpec, JobStatus
from gpuqueue.exceptions import AuthenticationError
from tests.api.support import JOBS, MINIMAL, error, submit

KEY = "k" * 40


@pytest.fixture
def client(components: Components) -> TestClient:
    return TestClient(
        create_app(components, api_key=KEY), headers={"Authorization": f"Bearer {KEY}"}
    )


class Attempts:
    """Moves jobs through their states without running anything."""

    def __init__(self, components: Components, tokens: ProgressTokens, clock: Any) -> None:
        self._database = components.database
        self._tokens = tokens
        self._clock = clock
        with self._database.write() as uow:
            uow.gpus.upsert(
                uuid="GPU-a", current_index=0, name="T", total_memory_mb=24576, now=clock.utc()
            )

    def start(self, job_id: str) -> str:
        """Run the job and return its progress token."""
        with self._database.write() as uow:
            lifecycle = JobLifecycle(uow, now=self._clock.utc())
            _, attempt = lifecycle.schedule(job_id, expected=JobStatus.QUEUED, gpu_uuids=["GPU-a"])
        self.move(job_id, JobStatus.STARTING, JobStatus.RUNNING)
        return self._tokens.issue(attempt.id)

    def move(self, job_id: str, *targets: JobStatus) -> None:
        for target in targets:
            with self._database.write() as uow:
                JobLifecycle(uow, now=self._clock.utc()).advance(
                    job_id, expected=uow.jobs.get(job_id).status, target=target
                )


@pytest.fixture
def attempts(components: Components, progress_tokens: ProgressTokens, clock: Any) -> Attempts:
    return Attempts(components, progress_tokens, clock)


def events(client: TestClient, job_id: str, **params: Any) -> list[dict[str, Any]]:
    response = client.get(f"{JOBS}/{job_id}/events", params=params)
    assert response.status_code == 200
    items: list[dict[str, Any]] = response.json()["items"]
    return items


class TestRetry:
    @pytest.mark.parametrize(
        "status", [JobStatus.FAILED, JobStatus.TIMED_OUT, JobStatus.INTERRUPTED]
    )
    def test_unsuccessful_job_is_queued_again(
        self, client: TestClient, attempts: Attempts, status: JobStatus
    ) -> None:
        job_id = submit(client)  # Allows no automatic retries.
        attempts.start(job_id)
        attempts.move(job_id, status)
        response = client.post(f"{JOBS}/{job_id}/retry")
        assert response.status_code == 202
        assert (response.json()["id"], response.json()["status"]) == (job_id, "QUEUED")
        job = client.get(f"{JOBS}/{job_id}").json()
        assert job["finished_at"] is None
        assert job["latest_attempt"]["status"] == status
        retry = events(client, job_id)[-2]
        assert retry["event_type"] == "job.retry_scheduled"
        assert retry["payload"]["reason"] == "requested"
        attempts.start(job_id)
        assert client.get(f"{JOBS}/{job_id}").json()["latest_attempt"]["attempt_number"] == 2

    def test_other_states_conflict(self, client: TestClient, attempts: Attempts) -> None:
        completed, cancelled, queued, running = (submit(client) for _ in range(4))
        attempts.start(completed)
        attempts.move(completed, JobStatus.COMPLETED)
        client.post(f"{JOBS}/{cancelled}/cancel")
        attempts.start(running)
        for job_id, status in [
            (completed, "COMPLETED"),
            (cancelled, "CANCELLED"),
            (queued, "QUEUED"),
            (running, "RUNNING"),
        ]:
            before = client.get(f"{JOBS}/{job_id}").json()
            body = error(client.post(f"{JOBS}/{job_id}/retry"), 409, "CONFLICT")
            assert body["details"]["status"] == status
            assert client.get(f"{JOBS}/{job_id}").json() == before
        error(client.post(f"{JOBS}/nope/retry"), 404, "NOT_FOUND")


class TestEvents:
    def test_order_and_pagination(self, client: TestClient, attempts: Attempts) -> None:
        job_id = submit(client, environment={"TOKEN": "hunter2"})
        attempts.start(job_id)
        listed = events(client, job_id)
        assert [event["sequence"] for event in listed] == list(range(1, len(listed) + 1))
        assert [event["event_type"] for event in listed] == [
            "job.submitted",
            "job.queued",
            "job.scheduled",
            "resource.reserved",
            "job.starting",
            "job.started",
        ]
        assert listed[0]["attempt_id"] is None
        attempt = client.get(f"{JOBS}/{job_id}").json()["latest_attempt"]
        assert listed[-1]["attempt_id"] == attempt["id"]
        assert events(client, job_id, limit=2, offset=2) == listed[2:4]
        assert events(client, job_id, offset=len(listed)) == []
        page = client.get(f"{JOBS}/{job_id}/events", params={"limit": 1})
        assert page.json()["pagination"] == {"total": 6, "limit": 1, "offset": 0}
        assert "hunter2" not in str(listed)

    def test_invalid_requests(self, client: TestClient) -> None:
        error(client.get(f"{JOBS}/nope/events"), 404, "NOT_FOUND")
        url = f"{JOBS}/{submit(client)}/events"
        for bad in ({"limit": 0}, {"limit": 501}, {"offset": -1}):
            error(client.get(url, params=bad), 422, "VALIDATION_ERROR")


class TestProgress:
    @staticmethod
    def report(client: TestClient, job_id: str, token: str, **body: Any) -> Any:
        return client.post(
            f"{JOBS}/{job_id}/progress", json=body, headers={"Authorization": f"Bearer {token}"}
        )

    def test_reporting(self, client: TestClient, attempts: Attempts) -> None:
        job_id = submit(client)
        token = attempts.start(job_id)
        response = self.report(
            client, job_id, token, progress_percent=50, progress_message="Generating frames"
        )
        assert response.status_code == 200
        shown = {
            "progress_percent": 50,
            "progress_message": "Generating frames",
            "progress_updated_at": response.json()["progress_updated_at"],
        }
        assert response.json() == shown
        assert shown.items() <= client.get(f"{JOBS}/{job_id}").json().items()
        assert client.get(f"{JOBS}/{job_id}").json()["status"] == "RUNNING"

        # Omitted means unchanged; null clears.
        assert self.report(client, job_id, token, progress_percent=60).json() == (
            shown | {"progress_percent": 60}
        )
        cleared = self.report(client, job_id, token, progress_message=None).json()
        assert (cleared["progress_percent"], cleared["progress_message"]) == (60, None)

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"progress_percent": 101},
            {"progress_percent": -1},
            {"progress_percent": "half"},
            {"progress_message": "x" * 501},
            {"status": "COMPLETED"},
        ],
    )
    def test_invalid_reports(
        self, client: TestClient, attempts: Attempts, body: dict[str, Any]
    ) -> None:
        job_id = submit(client)
        token = attempts.start(job_id)
        error(self.report(client, job_id, token, **body), 422, "VALIDATION_ERROR")

    def test_token_is_limited_to_its_attempt_and_this_endpoint(
        self, client: TestClient, attempts: Attempts
    ) -> None:
        job_id, other = submit(client), submit(client)
        token, other_token = attempts.start(job_id), attempts.start(other)

        def refused(job: str, credential: str) -> dict[str, Any]:
            return error(
                self.report(client, job, credential, progress_percent=1), 401, "UNAUTHORIZED"
            )

        # Indistinguishable, so that the answer does not reveal which jobs exist.
        assert refused(job_id, other_token) == refused("nope", token)
        refused(job_id, KEY)
        headers = {"Authorization": f"Bearer {token}"}
        for method, path in [
            ("GET", JOBS),
            ("POST", JOBS),
            ("GET", f"{JOBS}/{job_id}"),
            ("POST", f"{JOBS}/{job_id}/cancel"),
            ("GET", "/api/v1/gpus"),
        ]:
            error(client.request(method, path, headers=headers, json=MINIMAL), 401, "UNAUTHORIZED")

        attempts.move(job_id, JobStatus.FAILED)
        refused(job_id, token)
        client.post(f"{JOBS}/{job_id}/retry")
        refused(job_id, token)
        new_token = attempts.start(job_id)
        refused(job_id, token)
        assert self.report(client, job_id, new_token, progress_percent=1).status_code == 200

    def test_attempt_that_ends_between_checks(
        self, client: TestClient, components: Components, attempts: Attempts
    ) -> None:
        job_id = submit(client)
        attempt_id = components.jobs.authenticate_attempt(job_id, attempts.start(job_id))
        attempts.move(job_id, JobStatus.COMPLETED)
        with pytest.raises(AuthenticationError, match="progress token"):
            components.jobs.report_progress(attempt_id, {"progress_percent": 1})
        assert client.get(f"{JOBS}/{job_id}").json()["progress_percent"] is None

    def test_frequent_reports_do_not_flood_the_event_log(
        self, client: TestClient, attempts: Attempts, clock: Any
    ) -> None:
        job_id = submit(client)
        token = attempts.start(job_id)
        for percent in range(100):
            self.report(client, job_id, token, progress_percent=percent)
            clock.advance(0.25)  # 25 seconds in total.
        recorded = [
            event["payload"]["progress_percent"]
            for event in events(client, job_id)
            if event["event_type"] == "job.progress_updated"
        ]
        assert recorded == [0, 40, 80]
        assert client.get(f"{JOBS}/{job_id}").json()["progress_percent"] == 99


class TestIdempotency:
    @staticmethod
    def send(client: TestClient, key: str, **changes: Any) -> Any:
        return client.post(JOBS, json=MINIMAL | changes, headers={"Idempotency-Key": key})

    def test_repeated_request_returns_the_first_job(self, client: TestClient) -> None:
        first = self.send(client, "a")
        again = self.send(client, "a", priority="normal")  # The default, spelled out.
        assert (first.status_code, again.status_code) == (202, 202)
        assert again.json() == first.json()
        assert again.headers["Location"] == first.headers["Location"]
        assert self.send(client, "b").json()["id"] != first.json()["id"]
        client.post(f"{JOBS}/{first.json()['id']}/cancel")
        assert self.send(client, "a").json()["status"] == "CANCELLED"
        assert client.get(JOBS).json()["pagination"]["total"] == 2

    def test_reused_key_is_refused(self, client: TestClient) -> None:
        self.send(client, "a", environment={"T": "hunter2"})
        response = self.send(client, "a", environment={"T": "other"})
        error(response, 409, "IDEMPOTENCY_KEY_REUSED")
        assert "hunter2" not in response.text

    def test_repeat_succeeds_even_if_the_policy_check_would_now_fail(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        directory = tmp_path / "project"
        directory.mkdir()
        first = self.send(client, "a", working_dir=str(directory))
        directory.rmdir()
        assert self.send(client, "a", working_dir=str(directory)).json() == first.json()
        error(self.send(client, "b", working_dir=str(directory)), 400, "INVALID_JOB")

    def test_without_a_key_every_request_counts(self, client: TestClient) -> None:
        assert submit(client) != submit(client)

    @pytest.mark.parametrize("key", ["", "a b", "x" * 256])
    def test_invalid_keys(self, client: TestClient, key: str) -> None:
        error(self.send(client, key), 422, "VALIDATION_ERROR")

    def test_simultaneous_requests_create_one_job(self, components: Components) -> None:
        spec = JobSpec.model_validate(MINIMAL)
        with ThreadPoolExecutor(8) as pool:
            futures = [
                pool.submit(components.jobs.submit, spec, idempotency_key="a") for _ in range(24)
            ]
        assert len({future.result().id for future in futures}) == 1
        assert components.jobs.list().total == 1


class TestPausing:
    def asks(self, client: TestClient, job_id: str, token: str) -> Any:
        return client.get(f"{JOBS}/{job_id}/progress", headers={"Authorization": f"Bearer {token}"})

    def test_a_running_job_learns_of_the_request(
        self, client: TestClient, attempts: Attempts
    ) -> None:
        job_id = submit(client, execution={"pausable": True})
        token = attempts.start(job_id)
        assert self.asks(client, job_id, token).json() == {"pause_requested": False}
        response = client.post(f"{JOBS}/{job_id}/pause")
        assert (response.status_code, response.json()["status"]) == (202, "PAUSING")
        assert self.asks(client, job_id, token).json() == {"pause_requested": True}
        error(self.asks(client, job_id, KEY), 401, "UNAUTHORIZED")
        error(self.asks(client, submit(client), token), 401, "UNAUTHORIZED")
        attempts.move(job_id, JobStatus.PAUSED)
        error(self.asks(client, job_id, token), 401, "UNAUTHORIZED")
        assert client.get(JOBS, params={"status": "PAUSED"}).json()["items"][0]["id"] == job_id
        assert client.post(f"{JOBS}/{job_id}/resume").json()["status"] == "QUEUED"

    def test_refusals(self, client: TestClient, attempts: Attempts) -> None:
        job_id = submit(client)
        attempts.start(job_id)
        error(client.post(f"{JOBS}/{job_id}/pause"), 409, "CONFLICT")
        error(client.post(f"{JOBS}/{job_id}/resume"), 409, "CONFLICT")
        error(client.post(f"{JOBS}/none/pause"), 404, "NOT_FOUND")


def test_groups(client: TestClient) -> None:
    wanted = submit(client, group="team-a", resources={"vram_gb": 1, "placement": "pack"})
    submit(client)
    items = client.get(JOBS, params={"group": "team-a"}).json()["items"]
    assert [(item["id"], item["group"]) for item in items] == [(wanted, "team-a")]
    for name in ("*", "", "a b"):
        error(client.post(JOBS, json=MINIMAL | {"group": name}), 422, "VALIDATION_ERROR")
