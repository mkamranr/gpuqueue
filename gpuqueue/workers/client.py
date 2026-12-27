"""A worker's connection to the daemon."""

import ssl
from types import TracebackType
from typing import Self

import httpx
from pydantic import BaseModel, ValidationError

from gpuqueue.config import WorkerConfig, is_loopback_host
from gpuqueue.constants import API_PREFIX
from gpuqueue.domain import LogStream
from gpuqueue.exceptions import ConfigurationError, GPUQueueError
from gpuqueue.workers.credentials import WorkerCredentials
from gpuqueue.workers.protocol import LogPosition, SyncRequest, SyncResponse, WorkerIdentity


class DaemonUnreachableError(GPUQueueError):
    """There was no answer from the daemon."""

    code = "DAEMON_UNREACHABLE"


class DaemonRefusedError(GPUQueueError):
    """The daemon answered, but not with what was asked for."""

    code = "DAEMON_REFUSED"

    def __init__(self, message: str, *, status: int, error_code: str) -> None:
        super().__init__(message)
        self.status = status
        self.error_code = error_code


class DaemonClient:
    def __init__(
        self,
        credentials: WorkerCredentials,
        config: WorkerConfig,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.endpoint = credentials.endpoint
        url = httpx.URL(credentials.endpoint)
        try:
            # The system's certificates, like the programs that report progress, not httpx's own.
            context = ssl.create_default_context(
                cafile=None if config.ca_file is None else str(config.ca_file)
            )
        except OSError as exc:
            raise ConfigurationError(f"Cannot use worker.ca_file: {exc}") from None
        self._http = httpx.Client(
            base_url=credentials.endpoint + API_PREFIX,
            headers={
                "Authorization": f"Bearer {credentials.token}",
                "User-Agent": "gpuqueue-worker",
            },
            timeout=httpx.Timeout(30, connect=5),
            trust_env=not is_loopback_host(url.host),
            verify=context,
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._http.close()

    def identify(self) -> WorkerIdentity:
        return self._request(WorkerIdentity, "GET", "/worker")

    def sync(self, report: SyncRequest) -> SyncResponse:
        return self._request(
            SyncResponse,
            "POST",
            "/worker/sync",
            content=report.model_dump_json(exclude_defaults=True).encode(),
            headers={"Content-Type": "application/json"},
        )

    def send_log(self, attempt_id: str, stream: LogStream, *, offset: int, data: bytes) -> int:
        """Send output and return how much of it the daemon has."""
        return self._request(
            LogPosition,
            "POST",
            f"/worker/attempts/{attempt_id}/logs/{stream.value}",
            params={"offset": str(offset)},
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        ).next_offset

    def _request[M: BaseModel](
        self,
        model: type[M],
        method: str,
        path: str,
        *,
        content: bytes | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> M:
        try:
            response = self._http.request(
                method, path, content=content, params=params, headers=headers
            )
        except httpx.RequestError as exc:
            raise DaemonUnreachableError(
                f"Could not reach {self.endpoint}: {exc or type(exc).__name__}"
            ) from None
        if response.is_success:
            try:
                return model.model_validate_json(response.content)
            except ValidationError:
                raise DaemonRefusedError(
                    f"{self.endpoint} did not answer like a GPUQueue daemon.",
                    status=response.status_code,
                    error_code="INVALID_RESPONSE",
                ) from None
        try:
            error = response.json()["error"]
            code, message = str(error["code"]), str(error["message"])
        except (ValueError, KeyError, TypeError):
            # Not from the daemon; probably from a proxy.
            code = f"HTTP_{response.status_code}"
            message = f"{self.endpoint} answered with status {response.status_code}."
        raise DaemonRefusedError(message, status=response.status_code, error_code=code)
