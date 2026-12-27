"""Job endpoints."""

from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from pydantic import AwareDatetime

from gpuqueue.api.auth import (
    Audit,
    Caller,
    ReportingAttempt,
    require_job_control,
    require_submitter,
    require_viewer,
)
from gpuqueue.api.dependencies import JobManagerDependency, LogStoreDependency
from gpuqueue.api.schemas.common import DENIED, ErrorResponse
from gpuqueue.api.schemas.jobs import (
    AttemptRequestsResponse,
    EventListResponse,
    JobListResponse,
    JobResponse,
    JobStatusResponse,
    LogResponse,
    ProgressResponse,
    ProgressUpdate,
)
from gpuqueue.constants import (
    DEFAULT_LOG_BYTES,
    DEFAULT_PAGE_SIZE,
    MAX_IDEMPOTENCY_KEY_LENGTH,
    MAX_LOG_BYTES,
    MAX_PAGE_SIZE,
    MAX_TAIL_LINES,
)
from gpuqueue.domain import JobPriority, JobSpec, JobStatus, LogStream
from gpuqueue.execution import LogChunk

router = APIRouter(
    prefix="/jobs",
    tags=["jobs"],
    dependencies=[Depends(require_viewer)],
    responses=DENIED,
)
progress_router = APIRouter(
    prefix="/jobs", tags=["jobs"], responses={401: {"model": ErrorResponse}}
)
"""Separate, because it does not accept the API key."""

_BAD_REQUEST: Final[dict[int | str, dict[str, Any]]] = {400: {"model": ErrorResponse}}
_NOT_FOUND: Final[dict[int | str, dict[str, Any]]] = {404: {"model": ErrorResponse}}
_CONFLICT: Final[dict[int | str, dict[str, Any]]] = {409: {"model": ErrorResponse}}


@router.post(
    "",
    dependencies=[Depends(require_submitter)],
    status_code=status.HTTP_202_ACCEPTED,
    responses=_BAD_REQUEST | _CONFLICT,
)
def submit_job(
    spec: JobSpec,
    jobs: JobManagerDependency,
    request: Request,
    response: Response,
    caller: Caller,
    audit: Audit,
    idempotency_key: Annotated[
        str | None,
        Header(
            min_length=1,
            max_length=MAX_IDEMPOTENCY_KEY_LENGTH,
            pattern=r"^[\x21-\x7e]+$",
            description="A unique value of your choice that makes this request safe to repeat.",
        ),
    ] = None,
) -> JobStatusResponse:
    """Queue a job.

    Declared resources guide scheduling; they are not enforced on the process, and VRAM admission
    is best-effort.

    If a request with an `Idempotency-Key` is repeated, no second job is created; the first one is
    returned in its current state.
    """
    job = jobs.submit(spec, idempotency_key=idempotency_key, submitted_by=caller.name)
    audit("job.submit", job.id)
    response.headers["Location"] = request.app.url_path_for("get_job", job_id=job.id)
    return JobStatusResponse.model_validate(job)


@router.get("")
def list_jobs(
    jobs: JobManagerDependency,
    job_status: Annotated[
        list[JobStatus] | None,
        Query(alias="status", description="Repeat to match any of several states."),
    ] = None,
    priority: Literal["low", "normal", "high", "critical"] | None = None,
    group: str | None = None,
    created_after: AwareDatetime | None = None,
    created_before: AwareDatetime | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobListResponse:
    """List jobs, newest first."""
    page = jobs.list(
        statuses=job_status,
        priority=None if priority is None else JobPriority.from_label(priority),
        group=group,
        created_after=created_after,
        created_before=created_before,
        limit=limit,
        offset=offset,
    )
    return JobListResponse.build(page)


@router.get("/{job_id}", responses=_NOT_FOUND)
def get_job(job_id: str, jobs: JobManagerDependency) -> JobResponse:
    """Return a job and its latest attempt."""
    return JobResponse.build_detail(jobs.get(job_id))


@router.post(
    "/{job_id}/cancel",
    dependencies=[Depends(require_job_control)],
    status_code=status.HTTP_202_ACCEPTED,
    responses=_NOT_FOUND | _CONFLICT,
)
def cancel_job(job_id: str, jobs: JobManagerDependency, audit: Audit) -> JobStatusResponse:
    """Request cancellation.

    Asynchronous: `CANCELLING` means the process may still be running. Poll the job until it is
    `CANCELLED`. A job that was never scheduled is `CANCELLED` immediately.
    """
    job = jobs.cancel(job_id)
    audit("job.cancel", job_id)
    return JobStatusResponse.model_validate(job)


@router.post(
    "/{job_id}/retry",
    dependencies=[Depends(require_job_control)],
    status_code=status.HTTP_202_ACCEPTED,
    responses=_NOT_FOUND | _CONFLICT,
)
def retry_job(job_id: str, jobs: JobManagerDependency, audit: Audit) -> JobStatusResponse:
    """Queue a job that is `FAILED`, `TIMED_OUT`, or `INTERRUPTED` for another attempt.

    One in `RETRY_WAIT` is queued at once instead of after its delay.

    The job keeps its ID, and earlier attempts keep their logs.
    """
    job = jobs.retry(job_id)
    audit("job.retry", job_id)
    return JobStatusResponse.model_validate(job)


@router.post(
    "/{job_id}/pause",
    dependencies=[Depends(require_job_control)],
    status_code=status.HTTP_202_ACCEPTED,
    responses=_NOT_FOUND | _CONFLICT,
)
def pause_job(job_id: str, jobs: JobManagerDependency, audit: Audit) -> JobStatusResponse:
    """Hold back a job that waits, or ask a running one to save its work and exit.

    A running job must have been submitted as `pausable`. It is `PAUSING` until its program exits;
    nothing forces it to. It then is `PAUSED`, holds no GPU, and starts again after `resume`.
    """
    job = jobs.pause(job_id)
    audit("job.pause", job_id)
    return JobStatusResponse.model_validate(job)


@router.post(
    "/{job_id}/resume",
    dependencies=[Depends(require_job_control)],
    status_code=status.HTTP_202_ACCEPTED,
    responses=_NOT_FOUND | _CONFLICT,
)
def resume_job(job_id: str, jobs: JobManagerDependency, audit: Audit) -> JobStatusResponse:
    """Queue a `PAUSED` job, or let a `PAUSING` one carry on."""
    job = jobs.resume(job_id)
    audit("job.resume", job_id)
    return JobStatusResponse.model_validate(job)


@router.get("/{job_id}/events", responses=_NOT_FOUND)
def list_job_events(
    job_id: str,
    jobs: JobManagerDependency,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> EventListResponse:
    """List what has happened to a job, oldest first, including why it is waiting.

    To follow a job, pass the number of events received so far as `offset`.
    """
    return EventListResponse.build(jobs.list_events(job_id, limit=limit, offset=offset))


@progress_router.post("/{job_id}/progress")
def report_job_progress(
    update: ProgressUpdate, attempt_id: ReportingAttempt, jobs: JobManagerDependency
) -> ProgressResponse:
    """Report progress from inside a running job.

    Send the token from `GPUQUEUE_PROGRESS_TOKEN` to the URL in `GPUQUEUE_PROGRESS_URL`. The token
    only works for this endpoint and ends with the attempt. Progress never affects scheduling.
    """
    job = jobs.report_progress(attempt_id, update.model_dump(exclude_unset=True))
    return ProgressResponse.model_validate(job)


@progress_router.get("/{job_id}/progress")
def get_requests(
    attempt_id: ReportingAttempt, jobs: JobManagerDependency
) -> AttemptRequestsResponse:
    """Ask, from inside a running job, whether it should pause.

    If so, save your work and exit with code 75. Uses the same URL and token as reporting progress.
    """
    return AttemptRequestsResponse(pause_requested=jobs.pause_requested(attempt_id))


@router.get("/{job_id}/logs", responses=_NOT_FOUND)
def get_job_logs(
    job_id: str,
    jobs: JobManagerDependency,
    logs: LogStoreDependency,
    stream: LogStream = LogStream.STDOUT,
    attempt: Annotated[int | None, Query(ge=1, description="Defaults to the latest.")] = None,
    tail: Annotated[
        int | None,
        Query(ge=1, le=MAX_TAIL_LINES, description="Return the last lines; ignores `offset`."),
    ] = None,
    offset: Annotated[int, Query(ge=0, description="Byte offset to read from.")] = 0,
    limit: Annotated[
        int, Query(ge=4, le=MAX_LOG_BYTES, description="Most bytes to return.")
    ] = DEFAULT_LOG_BYTES,
) -> LogResponse:
    """Read captured output, including that of a running job.

    To follow a job, keep passing `next_offset` back as `offset`.
    """
    number, log = jobs.find_log(job_id, stream, attempt_number=attempt)
    if log is None:
        chunk = LogChunk("", 0, 0, 0)
    elif tail is not None:
        chunk = logs.tail(log.file_path, lines=tail, limit=limit)
    else:
        chunk = logs.read(log.file_path, offset=offset, limit=limit)
    return LogResponse(
        attempt=number,
        stream=stream,
        text=chunk.text,
        offset=chunk.offset,
        next_offset=chunk.next_offset,
        end_offset=chunk.end_offset,
    )
