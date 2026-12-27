"""Errors raised by the client. All derive from ``GPUQueueClientError``."""

from collections.abc import Mapping
from typing import Any

from gpuqueue.sdk.models import Job


class GPUQueueClientError(Exception):
    """Base class for every error the client raises about a request."""


class APIConnectionError(GPUQueueClientError):
    """The daemon could not be reached, or the connection broke.

    If this happens while submitting, the job may or may not have been accepted. Submit with an
    ``idempotency_key`` to be able to repeat the request safely.
    """


class APITimeoutError(APIConnectionError):
    """The daemon did not answer in time."""


class InvalidResponseError(GPUQueueClientError):
    """The answer was not understood; the endpoint may not be a compatible GPUQueue daemon."""


class APIError(GPUQueueClientError):
    """The daemon answered with an error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        code: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.message = message
        self.status_code = status_code
        self.code = code
        """Stable and machine-readable, for example ``INVALID_JOB``."""
        self.details = dict(details or {})
        super().__init__(f"{message} [{code}]")


class InvalidRequestError(APIError):
    """The request is invalid or against the server's policy (400 or 422)."""


class AuthenticationError(APIError):
    """The API key is missing or wrong (401)."""


class PermissionDeniedError(APIError):
    """The API key does not allow this (403)."""


class NotFoundError(APIError):
    """There is no such job, attempt, or GPU (404)."""


class ConflictError(APIError):
    """The job's current state does not allow this (409)."""


class ServerError(APIError):
    """The daemon failed (5xx)."""


class WaitTimeoutError(GPUQueueClientError, TimeoutError):
    """The job did not finish in the time given to ``wait``. It has not been cancelled."""

    def __init__(self, job_id: str, timeout: float, job: Job | None) -> None:
        self.job_id = job_id
        self.job = job
        """The job as last seen, or ``None`` if it was never retrieved."""
        state = f" (last seen {job.status.value})" if job else ""
        super().__init__(f"Job '{job_id}' did not finish within {timeout:g} seconds{state}.")
