"""The synchronous client."""

import ipaddress
import itertools
import os
import time
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from types import TracebackType
from typing import Any, Final, Literal, Self
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

from gpuqueue.sdk.exceptions import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    InvalidResponseError,
    NotFoundError,
    PermissionDeniedError,
    ServerError,
    WaitTimeoutError,
)
from gpuqueue.sdk.models import (
    GPU,
    AuditPage,
    EventPage,
    Health,
    Identity,
    Job,
    JobPage,
    JobReceipt,
    Key,
    KeySecret,
    LogChunk,
    MemoryEstimate,
    Queue,
    SystemInfo,
    SystemMetrics,
    Version,
    Worker,
    WorkerToken,
)

DEFAULT_ENDPOINT: Final = "http://127.0.0.1:8765"

Priority = Literal["low", "normal", "high", "critical"]
Placement = Literal["any", "pack", "spread", "separate"]
Role = Literal["monitor", "viewer", "submitter", "admin"]
GPUSelector = str | int | Sequence[str | int]

_API_PREFIX: Final = "/api/v1"
_RETRIED_STATUSES: Final = frozenset({502, 503, 504})
_FIRST_RETRY_DELAY_SECONDS: Final = 0.2


class _GPUList(BaseModel):
    items: list[GPU]


class _WorkerList(BaseModel):
    items: list[Worker]


class _KeyList(BaseModel):
    items: list[Key]


class GPUQueue:
    """Client for one GPUQueue daemon.

    It holds pooled connections, so reuse one instance and close it, or use it in a ``with`` block.
    An instance can be shared between threads.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        api_key: str | None = None,
        *,
        connect_timeout: float = 5,
        read_timeout: float = 30,
        read_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Create a client. This does not contact the daemon.

        ``endpoint`` defaults to ``$GPUQUEUE_ENDPOINT``, else ``http://127.0.0.1:8765``, and
        ``api_key`` to ``$GPUQUEUE_API_KEY``. Requests that only read are repeated up to
        ``read_retries`` times if the daemon cannot be reached; others never are. ``transport``
        replaces the network, for tests.
        """
        if read_retries < 0:
            raise ValueError("read_retries must not be negative")
        url = _parse_endpoint(endpoint or os.environ.get("GPUQUEUE_ENDPOINT") or DEFAULT_ENDPOINT)
        self.endpoint = str(url).rstrip("/")
        self._read_retries = read_retries
        self._read_timeout = read_timeout
        self._connect_timeout = connect_timeout
        headers = {"Accept": "application/json", "User-Agent": "gpuqueue-python"}
        key = (api_key or os.environ.get("GPUQUEUE_API_KEY") or "").strip()
        if key:
            if not key.isascii() or not key.isprintable():
                raise ValueError("the API key contains invalid characters")
            headers["Authorization"] = f"Bearer {key}"
        self._http = httpx.Client(
            base_url=self.endpoint + _API_PREFIX,
            headers=headers,
            # Never send the key for a daemon on this machine through a proxy.
            trust_env=not _is_loopback(url.host),
            transport=transport,
        )

    def __repr__(self) -> str:
        return f"GPUQueue(endpoint={self.endpoint!r})"

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the connections. The client cannot be used afterwards."""
        self._http.close()

    # Jobs

    def submit(
        self,
        command: Sequence[str | os.PathLike[str]],
        *,
        name: str | None = None,
        group: str | None = None,
        working_dir: str | os.PathLike[str] | None = None,
        gpu: GPUSelector = "auto",
        gpu_count: int = 1,
        vram_gb: float | None = None,
        cpu_cores: int | None = None,
        system_ram_gb: float | None = None,
        exclusive: bool = False,
        placement: Placement = "any",
        worker: str | None = None,
        priority: Priority = "normal",
        timeout_seconds: int | None = None,
        retries: int = 0,
        termination_grace_seconds: float | None = None,
        pausable: bool = False,
        environment: Mapping[str, str] | None = None,
        metadata: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> JobReceipt:
        """Queue a job.

        ``command`` is a list of arguments and is never interpreted by a shell. ``worker`` is the
        machine to run on: a worker's name, ``local`` for the daemon's own, or ``any``. If it is
        not given, the server decides, which usually means its own. ``command`` and
        ``working_dir`` refer to that machine; nothing is copied there. ``vram_gb`` is meant per
        GPU and required unless the server allows jobs of unknown size. ``timeout_seconds``
        limits how long the job may run, not this call. This request is never repeated
        automatically; pass an ``idempotency_key`` to be able to repeat it yourself without
        creating a second job.
        """
        if isinstance(command, str | bytes | os.PathLike):
            raise TypeError("command must be a list of arguments, for example ['python', 'a.py']")
        resources = {
            "gpu": gpu if isinstance(gpu, str | int) else list(gpu),
            "vram_gb": vram_gb,
            "cpu_cores": cpu_cores,
            "system_ram_gb": system_ram_gb,
            "exclusive": exclusive,
            # Only if used, so that daemons from before 0.4 still accept everything else.
            "gpu_count": gpu_count if gpu_count != 1 else None,
            "placement": placement if placement != "any" else None,
            "worker": worker,
        }
        execution = {
            "timeout_seconds": timeout_seconds,
            "retries": retries,
            "termination_grace_seconds": termination_grace_seconds,
            "pausable": pausable or None,
        }
        body = {
            "command": [os.fspath(argument) for argument in command],
            "name": name,
            "group": group,
            "working_dir": None if working_dir is None else os.fspath(working_dir),
            "resources": _without_none(resources),
            "priority": priority,
            "execution": _without_none(execution),
            "environment": dict(environment or {}),
            "metadata": dict(metadata or {}),
        }
        headers = {} if idempotency_key is None else {"Idempotency-Key": idempotency_key}
        return self._post(JobReceipt, "/jobs", json=_without_none(body), headers=headers)

    def get_job(self, job_id: str) -> Job:
        return self._get(Job, f"/jobs/{_segment(job_id)}")

    def list_jobs(
        self,
        *,
        status: str | Iterable[str] | None = None,
        priority: Priority | None = None,
        group: str | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> JobPage:
        """Return one page of jobs, newest first. Times need a time zone."""
        return self._get(
            JobPage,
            "/jobs",
            {
                "status": [status] if isinstance(status, str) else status and list(status),
                "priority": priority,
                "group": group,
                "created_after": created_after and created_after.isoformat(),
                "created_before": created_before and created_before.isoformat(),
                "limit": limit,
                "offset": offset,
            },
        )

    def cancel(self, job_id: str) -> JobReceipt:
        """Request cancellation.

        ``CANCELLING`` means that the process may still be running. Use ``wait`` to learn when it
        has ended.
        """
        return self._post(JobReceipt, f"/jobs/{_segment(job_id)}/cancel")

    def retry(self, job_id: str) -> JobReceipt:
        """Queue a job that failed, timed out, or was interrupted for another attempt."""
        return self._post(JobReceipt, f"/jobs/{_segment(job_id)}/retry")

    def pause(self, job_id: str) -> JobReceipt:
        """Hold back a waiting job, or ask a running one to save its work and exit.

        A running job must have been submitted as ``pausable``. It is ``PAUSING`` until its program
        exits, which nothing forces it to do.
        """
        return self._post(JobReceipt, f"/jobs/{_segment(job_id)}/pause")

    def resume(self, job_id: str) -> JobReceipt:
        """Queue a paused job again, or let a ``PAUSING`` one carry on."""
        return self._post(JobReceipt, f"/jobs/{_segment(job_id)}/resume")

    def estimate_memory(self, name: str, *, group: str | None = None) -> MemoryEstimate:
        """Estimate ``vram_gb`` from what completed jobs with this name and group really used."""
        return self._get(MemoryEstimate, "/estimates/memory", {"name": name, "group": group})

    def wait(self, job_id: str, *, timeout: float | None = None, poll_interval: float = 2) -> Job:
        """Poll until the job is over and return it, whether or not it succeeded.

        A paused job is not over.

        Raises ``WaitTimeoutError`` after ``timeout`` seconds, without cancelling the job. ``None``
        waits indefinitely, but errors, such as the daemon becoming unreachable, still end the wait.
        """
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must not be negative")
        deadline = None if timeout is None else time.monotonic() + timeout
        path = f"/jobs/{_segment(job_id)}"
        job: Job | None = None
        while True:
            try:
                job = self._get(Job, path, deadline=deadline)
            except APIConnectionError:
                if timeout is None or deadline is None or time.monotonic() < deadline:
                    raise
                raise WaitTimeoutError(job_id, timeout, job) from None
            if job.status.is_terminal:
                return job
            delay = poll_interval
            if timeout is not None and deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WaitTimeoutError(job_id, timeout, job)
                delay = min(delay, remaining)
            time.sleep(delay)

    def get_logs(
        self,
        job_id: str,
        *,
        stream: Literal["stdout", "stderr"] = "stdout",
        attempt: int | None = None,
        tail: int | None = None,
        offset: int = 0,
        limit: int | None = None,
    ) -> LogChunk:
        """Return captured output, by default the first 64 KiB of the latest attempt.

        ``tail`` returns the last lines instead. To follow a running job, keep passing
        ``next_offset`` as ``offset``.
        """
        return self._get(
            LogChunk,
            f"/jobs/{_segment(job_id)}/logs",
            {
                "stream": stream,
                "attempt": attempt,
                "tail": tail,
                "offset": offset,
                "limit": limit,
            },
        )

    def get_events(self, job_id: str, *, limit: int = 50, offset: int = 0) -> EventPage:
        """Return what has happened to a job, oldest first, including why it is waiting."""
        return self._get(
            EventPage, f"/jobs/{_segment(job_id)}/events", {"limit": limit, "offset": offset}
        )

    def queue(self, *, limit: int = 100) -> Queue:
        """Return which jobs hold a GPU and which wait, in order, and why.

        ``limit`` applies to waiting jobs.
        """
        return self._get(Queue, "/queue", {"limit": limit})

    # GPUs

    def list_gpus(self) -> list[GPU]:
        """Return every GPU ever detected, including those no longer present."""
        return self._get(_GPUList, "/gpus").items

    def get_gpu(self, gpu_uuid: str) -> GPU:
        return self._get(GPU, f"/gpus/{_segment(gpu_uuid)}")

    def enable_gpu(self, gpu_uuid: str) -> GPU:
        return self._post(GPU, f"/gpus/{_segment(gpu_uuid)}/enable")

    def disable_gpu(self, gpu_uuid: str) -> GPU:
        """Stop assigning jobs to a GPU. Jobs already assigned to it continue."""
        return self._post(GPU, f"/gpus/{_segment(gpu_uuid)}/disable")

    # Workers

    def list_workers(self) -> list[Worker]:
        """Return the other machines that run jobs for this daemon."""
        return self._get(_WorkerList, "/workers").items

    def get_worker(self, name: str) -> Worker:
        return self._get(Worker, f"/workers/{_segment(name)}")

    def add_worker(self, name: str) -> WorkerToken:
        """Register a worker. Its token is returned only now; ``gpuqueue worker join`` needs it."""
        return self._post(WorkerToken, "/workers", json={"name": name})

    def renew_worker_token(self, name: str) -> WorkerToken:
        """Replace a worker's token. The old one stops working at once."""
        return self._post(WorkerToken, f"/workers/{_segment(name)}/token")

    def enable_worker(self, name: str) -> Worker:
        return self._post(Worker, f"/workers/{_segment(name)}/enable")

    def disable_worker(self, name: str) -> Worker:
        """Stop assigning jobs to a worker. Jobs already assigned to it continue."""
        return self._post(Worker, f"/workers/{_segment(name)}/disable")

    def remove_worker(self, name: str, *, force: bool = False) -> None:
        """Remove a worker.

        ``force`` also does so while jobs are assigned to it, and declares them interrupted. Only
        use it if you know that their processes are gone.
        """
        response = self._send(
            "DELETE", f"/workers/{_segment(name)}", params={"force": str(force).lower()}
        )
        _raise_for_error(response)

    # Access

    def identity(self) -> Identity:
        """Return which key this client uses and what it allows."""
        return self._get(Identity, "/identity")

    def list_keys(self) -> list[Key]:
        """Return the named keys. The daemon's main key is not among them."""
        return self._get(_KeyList, "/keys").items

    def add_key(self, name: str, role: Role, *, expires_in_days: float | None = None) -> KeySecret:
        """Create an API key. It is returned only now."""
        body = {"name": name, "role": role, "expires_in_days": expires_in_days}
        return self._post(KeySecret, "/keys", json=_without_none(body))

    def renew_key(self, name: str, *, expires_in_days: float | None = None) -> KeySecret:
        """Replace a key. The old one stops working at once."""
        body = _without_none({"expires_in_days": expires_in_days})
        return self._post(KeySecret, f"/keys/{_segment(name)}/renew", json=body)

    def remove_key(self, name: str) -> None:
        """Remove a key. It stops working at once; jobs submitted with it carry on."""
        _raise_for_error(self._send("DELETE", f"/keys/{_segment(name)}"))

    def audit(
        self,
        *,
        actor: str | None = None,
        action: str | None = None,
        target: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> AuditPage:
        """Return what was changed through the API and with which key, newest first."""
        return self._get(
            AuditPage,
            "/audit",
            {"actor": actor, "action": action, "target": target, "limit": limit, "offset": offset},
        )

    # System

    def health(self) -> Health:
        """Return the daemon's health, even if it is bad. This needs no API key."""
        response = self._send_read("/health", None, None, accepted_status=503)
        return _parse(Health, response)

    def version(self) -> Version:
        return self._get(Version, "/version")

    def system_info(self) -> SystemInfo:
        return self._get(SystemInfo, "/system/info")

    def system_metrics(self) -> SystemMetrics:
        return self._get(SystemMetrics, "/system/metrics")

    # Transport

    def _get[M: BaseModel](
        self,
        model: type[M],
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        deadline: float | None = None,
    ) -> M:
        return _parse(model, self._send_read(path, params, deadline))

    def _post[M: BaseModel](
        self,
        model: type[M],
        path: str,
        *,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> M:
        # Never repeated: it might have taken effect although the answer was lost.
        response = self._send("POST", path, json=json, headers=headers)
        _raise_for_error(response)
        return _parse(model, response)

    def _send_read(
        self,
        path: str,
        params: Mapping[str, Any] | None,
        deadline: float | None,
        *,
        accepted_status: int | None = None,
    ) -> httpx.Response:
        query = _without_none(params or {})
        for attempt in itertools.count():
            delay = _FIRST_RETRY_DELAY_SECONDS * 2**attempt
            response, failure = None, None
            try:
                response = self._send("GET", path, params=query, deadline=deadline)
            except APIConnectionError as exc:
                failure = exc
            else:
                if response.status_code == accepted_status:
                    return response
                if response.status_code not in _RETRIED_STATUSES:
                    break
            # Judged after the request, which may have used up the time that was left.
            too_late = deadline is not None and time.monotonic() + delay >= deadline
            if attempt >= self._read_retries or too_late:
                if failure is not None:
                    raise failure
                break
            time.sleep(delay)
        assert response is not None  # noqa: S101 - failures were raised above
        _raise_for_error(response)
        return response

    def _send(
        self, method: str, path: str, *, deadline: float | None = None, **options: Any
    ) -> httpx.Response:
        read, connect = self._read_timeout, self._connect_timeout
        if deadline is not None:
            remaining = max(deadline - time.monotonic(), 0.05)
            read, connect = min(read, remaining), min(connect, remaining)
        try:
            return self._http.request(
                method, path, timeout=httpx.Timeout(read, connect=connect), **options
            )
        except httpx.TimeoutException as exc:
            raise APITimeoutError(f"{self.endpoint} did not answer in time.") from exc
        except httpx.RequestError as exc:
            raise APIConnectionError(
                f"Could not communicate with {self.endpoint}: {exc or type(exc).__name__}"
            ) from exc


def _parse_endpoint(endpoint: str) -> httpx.URL:
    try:
        url = httpx.URL(endpoint)
    except httpx.InvalidURL as exc:
        raise ValueError(f"the endpoint is not a valid URL: {exc}") from None
    if url.scheme not in ("http", "https") or not url.host:
        raise ValueError("the endpoint must look like http://127.0.0.1:8765")
    if url.userinfo or url.query or url.fragment:
        raise ValueError("the endpoint must not contain credentials, a query, or a fragment")
    return url


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _segment(identifier: str) -> str:
    """Quote an identifier so that it cannot address anything but one record."""
    if identifier in ("", ".", ".."):
        raise ValueError("the ID must not be empty")
    return quote(identifier, safe="")


def _without_none(values: Mapping[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in values.items() if value is not None}


def _parse[M: BaseModel](model: type[M], response: httpx.Response) -> M:
    try:
        return model.model_validate_json(response.content)
    except ValidationError:
        # Not chained: it would repeat the content of the response.
        raise InvalidResponseError(
            f"{response.request.url.host} did not answer like a compatible GPUQueue daemon."
        ) from None


def _raise_for_error(response: httpx.Response) -> None:
    if response.is_success:
        return
    status = response.status_code
    try:
        error = response.json()["error"]
        code, message, details = str(error["code"]), str(error["message"]), error["details"]
    except (ValueError, KeyError, TypeError):
        # Not from the daemon; probably from a proxy.
        code, message, details = f"HTTP_{status}", f"The server answered with status {status}.", {}
    if not isinstance(details, dict):
        details = {}
    if code == "VALIDATION_ERROR":
        # The message alone does not say what is wrong.
        problems = "; ".join(
            f"{problem.get('field')}: {problem.get('message')}"
            for problem in details.get("problems", [])
            if isinstance(problem, dict)
        )
        message = f"{message} {problems}".strip()
    kind: type[APIError] = APIError
    if status in (400, 422):
        kind = InvalidRequestError
    elif status == 401:
        kind = AuthenticationError
    elif status == 403:
        kind = PermissionDeniedError
    elif status == 404:
        kind = NotFoundError
    elif status == 409:
        kind = ConflictError
    elif status >= 500:
        kind = ServerError
    raise kind(message, status_code=status, code=code, details=details)
