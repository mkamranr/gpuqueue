"""Queue endpoint."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from gpuqueue.api.auth import require_api_key
from gpuqueue.api.dependencies import ComponentsDependency
from gpuqueue.api.schemas.common import ErrorResponse
from gpuqueue.api.schemas.queue import QueueResponse
from gpuqueue.constants import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE

router = APIRouter(
    tags=["queue"],
    dependencies=[Depends(require_api_key)],
    responses={401: {"model": ErrorResponse}},
)


@router.get("/queue")
def get_queue(
    components: ComponentsDependency,
    limit: Annotated[
        int, Query(ge=1, le=MAX_PAGE_SIZE, description="Most waiting jobs to return.")
    ] = DEFAULT_PAGE_SIZE,
) -> QueueResponse:
    """Describe which jobs hold a GPU, and which wait, in what order, and why.

    The reasons are worked out for this request, with the rules the scheduler uses.
    """
    return QueueResponse.build(components.queue.read(limit=limit))
