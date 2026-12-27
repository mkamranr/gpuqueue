"""Endpoints that workers call. Only this version of GPUQueue's own worker should use them."""

from typing import Annotated, Any, Final

from fastapi import APIRouter, HTTPException, Query, Request, status
from starlette.concurrency import run_in_threadpool

from gpuqueue import __version__
from gpuqueue.api.auth import CallingWorker
from gpuqueue.api.dependencies import WorkerHubDependency
from gpuqueue.api.schemas.common import ErrorResponse
from gpuqueue.domain import LogStream
from gpuqueue.workers.protocol import (
    MAX_LOG_CHUNK_BYTES,
    PROTOCOL_VERSION,
    LogPosition,
    SyncRequest,
    SyncResponse,
    WorkerIdentity,
)

router = APIRouter(
    prefix="/worker", tags=["worker protocol"], responses={401: {"model": ErrorResponse}}
)

_CONFLICT: Final[dict[int | str, dict[str, Any]]] = {409: {"model": ErrorResponse}}


@router.get("")
def identify(worker: CallingWorker) -> WorkerIdentity:
    """Tell a worker who it is, so that it can check its token."""
    return WorkerIdentity(name=worker, version=__version__, protocol=PROTOCOL_VERSION)


@router.post("/sync", responses=_CONFLICT)
def sync(report: SyncRequest, worker: CallingWorker, hub: WorkerHubDependency) -> SyncResponse:
    """Take in a worker's whole state and answer with what should be different."""
    return hub.sync(worker, report)


@router.post("/attempts/{attempt_id}/logs/{stream}", responses=_CONFLICT)
async def append_log(
    attempt_id: str,
    stream: LogStream,
    worker: CallingWorker,
    hub: WorkerHubDependency,
    request: Request,
    offset: Annotated[int, Query(ge=0)],
) -> LogPosition:
    """Add output of an attempt, whose first byte has the given position in the whole output.

    An empty body asks how much has arrived.
    """
    data = bytearray()
    async for part in request.stream():
        data += part
        if len(data) > MAX_LOG_CHUNK_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Too much output at once.")
    end = await run_in_threadpool(
        hub.append_log, worker, attempt_id, stream, offset=offset, data=bytes(data)
    )
    return LogPosition(next_offset=end)
