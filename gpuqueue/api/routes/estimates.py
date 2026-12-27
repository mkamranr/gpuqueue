"""Memory estimates."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from gpuqueue.api.auth import require_viewer
from gpuqueue.api.dependencies import JobManagerDependency
from gpuqueue.api.schemas.common import DENIED
from gpuqueue.api.schemas.jobs import MemoryEstimateResponse
from gpuqueue.constants import MAX_GROUP_LENGTH, MAX_JOB_NAME_LENGTH

router = APIRouter(
    tags=["jobs"],
    dependencies=[Depends(require_viewer)],
    responses=DENIED,
)


@router.get("/estimates/memory")
def estimate_memory(
    jobs: JobManagerDependency,
    name: Annotated[str, Query(min_length=1, max_length=MAX_JOB_NAME_LENGTH)],
    group: Annotated[str | None, Query(max_length=MAX_GROUP_LENGTH)] = None,
) -> MemoryEstimateResponse:
    """Estimate what a job needs from the measured use of completed jobs with the same name.

    Both the name and the group must match. `vram_gb` is null until enough runs were measured.
    """
    return MemoryEstimateResponse.model_validate(jobs.estimate_memory(name=name, group=group))
