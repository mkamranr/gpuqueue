"""Python client for the GPUQueue daemon.

This package only talks to the REST API. It must not import any other part of GPUQueue.
"""

from gpuqueue.sdk.client import GPUQueue, Priority
from gpuqueue.sdk.exceptions import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError,
    ConflictError,
    GPUQueueClientError,
    InvalidRequestError,
    InvalidResponseError,
    NotFoundError,
    PermissionDeniedError,
    ServerError,
    WaitTimeoutError,
)
from gpuqueue.sdk.models import Job, JobReceipt, JobStatus

__all__ = [
    "APIConnectionError",
    "APIError",
    "APITimeoutError",
    "AuthenticationError",
    "ConflictError",
    "GPUQueue",
    "GPUQueueClientError",
    "InvalidRequestError",
    "InvalidResponseError",
    "Job",
    "JobReceipt",
    "JobStatus",
    "NotFoundError",
    "PermissionDeniedError",
    "Priority",
    "ServerError",
    "WaitTimeoutError",
]
