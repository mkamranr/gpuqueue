"""``gpuqueue jobs`` commands."""

import shlex
import sys
import time
from collections.abc import Iterator
from typing import Annotated, Final, Literal

import typer

from gpuqueue.cli.support import (
    ConfigOption,
    EndpointOption,
    ExitCode,
    JobID,
    OutputFormat,
    OutputOption,
    cell,
    connect,
    print_fields,
    print_json,
    print_table,
)
from gpuqueue.sdk import GPUQueue, JobReceipt, JobStatus
from gpuqueue.sdk.client import Priority
from gpuqueue.sdk.models import Attempt, Job, JobSummary, LogChunk

app = typer.Typer(no_args_is_help=True, help="Inspect and control jobs.")

_LOG_BYTES: Final = 1024 * 1024
_FOLLOW_INTERVAL_SECONDS: Final = 1

Stream = Literal["stdout", "stderr"]
Limit = Annotated[int, typer.Option(min=1, max=500, help="How many to show.")]
Offset = Annotated[int, typer.Option(min=0, help="How many to skip.")]


@app.command("list")
def list_jobs(
    status: Annotated[
        list[JobStatus] | None,
        typer.Option(case_sensitive=False, help="Only this status; repeatable."),
    ] = None,
    priority: Annotated[Priority | None, typer.Option(help="Only this priority.")] = None,
    group: Annotated[str | None, typer.Option(help="Only this group.")] = None,
    limit: Limit = 50,
    offset: Offset = 0,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """List jobs, newest first."""
    with connect(endpoint, config) as queue:
        page = queue.list_jobs(
            status=status, priority=priority, group=group, limit=limit, offset=offset
        )
    if output is OutputFormat.JSON:
        print_json(page)
        return
    print_table(
        ("ID", "STATUS", "PRIORITY", "PROGRESS", "CREATED", "NAME"),
        [
            (job.id, job.status, job.priority, _percent(job), job.created_at, job.name)
            for job in page.items
        ],
    )
    _note_remaining(offset, len(page.items), page.pagination.total)


@app.command()
def get(
    job_id: JobID,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Show one job."""
    with connect(endpoint, config) as queue:
        job = queue.get_job(job_id)
    if output is OutputFormat.JSON:
        print_json(job)
    else:
        _print_job(job)


@app.command()
def cancel(
    job_id: JobID,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Cancel a job. CANCELLING means that its process is still being stopped."""
    with connect(endpoint, config) as queue:
        _print_receipt(queue.cancel(job_id), output)


@app.command()
def retry(
    job_id: JobID,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Queue a job that failed, timed out, or was interrupted for another attempt."""
    with connect(endpoint, config) as queue:
        _print_receipt(queue.retry(job_id), output)


@app.command()
def pause(
    job_id: JobID,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Hold back a waiting job, or ask a running one to save its work and exit.

    A running job must have been submitted with --pausable.
    """
    with connect(endpoint, config) as queue:
        _print_receipt(queue.pause(job_id), output)


@app.command()
def resume(
    job_id: JobID,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Queue a paused job again."""
    with connect(endpoint, config) as queue:
        _print_receipt(queue.resume(job_id), output)


@app.command()
def wait(
    job_id: JobID,
    timeout: Annotated[
        float | None, typer.Option(min=0, help="Seconds to wait. The job is not cancelled.")
    ] = None,
    poll_interval: Annotated[float, typer.Option(min=0.05, help="Seconds between checks.")] = 2,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Wait until a job is over. Exits with 0 only if it completed."""
    with connect(endpoint, config) as queue:
        job = queue.wait(job_id, timeout=timeout, poll_interval=poll_interval)
    if output is OutputFormat.JSON:
        print_json(job)
    else:
        typer.echo(job.status.value)
        if job.error_message:
            typer.echo(f"Error: {cell(job.error_message)}", err=True)
    if job.status is not JobStatus.COMPLETED:
        raise typer.Exit(ExitCode.JOB_UNSUCCESSFUL)


@app.command()
def logs(
    job_id: JobID,
    stream: Annotated[Stream, typer.Option(help="Which output to show.")] = "stdout",
    attempt: Annotated[
        int | None, typer.Option(min=1, help="Attempt number. Defaults to the latest.")
    ] = None,
    tail: Annotated[
        int | None, typer.Option(min=1, max=10_000, help="Show only the last lines.")
    ] = None,
    follow: Annotated[
        bool, typer.Option("--follow", "-f", help="Keep printing until the job is over.")
    ] = False,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
) -> None:
    """Print a job's output exactly as captured."""
    with connect(endpoint, config) as queue:
        chunks = (_follow if follow else _read)(queue, job_id, stream, attempt, tail)
        shown, expected = None, 0
        for chunk in chunks:
            if chunk.attempt == 0:
                typer.echo("The job has not started yet.", err=True)
            if chunk.attempt != shown:
                # With --tail, output is meant to start late, but only at first.
                expected = chunk.offset if tail and shown is None else 0
            if chunk.offset > expected:
                typer.echo("[older output was dropped]", err=True)
            sys.stdout.write(chunk.text)
            sys.stdout.flush()
            shown, expected = chunk.attempt, chunk.next_offset


def _read(
    queue: GPUQueue, job_id: str, stream: Stream, attempt: int | None, tail: int | None
) -> Iterator[LogChunk]:
    chunk = queue.get_logs(job_id, stream=stream, attempt=attempt, tail=tail, limit=_LOG_BYTES)
    yield chunk
    # Up to where the output ended at first: a busy job could otherwise keep this going forever.
    end = chunk.end_offset
    while chunk.text and chunk.next_offset < end:
        chunk = queue.get_logs(
            job_id,
            stream=stream,
            attempt=chunk.attempt,
            offset=chunk.next_offset,
            limit=_LOG_BYTES,
        )
        yield chunk


def _follow(
    queue: GPUQueue, job_id: str, stream: Stream, attempt: int | None, tail: int | None
) -> Iterator[LogChunk]:
    current, offset = attempt, 0
    while True:
        # Checked before reading, so that nothing written up to the end is missed.
        job = queue.get_job(job_id)
        latest = job.latest_attempt
        over = job.status.is_terminal
        if latest is not None:
            if attempt is not None:
                over = over or latest.attempt_number > attempt or _has_ended(latest)
            current = current or latest.attempt_number
            while True:
                chunk = queue.get_logs(
                    job_id,
                    stream=stream,
                    attempt=current,
                    tail=tail,
                    offset=0 if tail else offset,
                    limit=_LOG_BYTES,
                )
                tail, offset = None, chunk.next_offset
                if chunk.text:
                    yield chunk
                elif attempt is None and current < latest.attempt_number:
                    current, offset = current + 1, 0  # The job has been retried.
                else:
                    break
        if over:
            return
        time.sleep(_FOLLOW_INTERVAL_SECONDS)


@app.command()
def events(
    job_id: JobID,
    limit: Limit = 50,
    offset: Offset = 0,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Show what has happened to a job, including why it is waiting."""
    with connect(endpoint, config) as queue:
        page = queue.get_events(job_id, limit=limit, offset=offset)
    if output is OutputFormat.JSON:
        print_json(page)
        return
    print_table(
        ("TIME", "EVENT", "DETAILS"),
        [
            (
                event.created_at,
                event.event_type,
                " ".join(f"{key}={value}" for key, value in event.payload.items()),
            )
            for event in page.items
        ],
    )
    _note_remaining(offset, len(page.items), page.pagination.total)


def _has_ended(attempt: Attempt) -> bool:
    return attempt.status.is_terminal or attempt.status is JobStatus.PAUSED


def _note_remaining(offset: int, shown: int, total: int) -> None:
    if offset + shown < total:
        typer.echo(f"{total - offset - shown} more; use --offset {offset + shown}.", err=True)


def _print_receipt(receipt: JobReceipt, output: OutputFormat) -> None:
    if output is OutputFormat.JSON:
        print_json(receipt)
    else:
        typer.echo(receipt.status.value)


def _percent(job: JobSummary) -> str | None:
    return None if job.progress_percent is None else f"{job.progress_percent:.0f}%"


def _print_job(job: Job) -> None:
    progress = " ".join(filter(None, (_percent(job), job.progress_message)))
    vram, peak, several = job.resources.vram_gb, job.peak_memory_mb, job.resources.gpu_count > 1
    fields: list[tuple[str, object]] = [
        ("ID", job.id),
        ("Name", job.name),
        ("Group", job.group),
        ("Status", job.status),
        ("Error", job.error_message),
        ("Progress", progress or None),
        ("Priority", job.priority),
        ("Submitted with", job.submitted_by and f"key '{job.submitted_by}'"),
        ("Command", shlex.join(job.command)),
        ("Directory", job.working_dir),
        ("GPU", job.resources.gpu),
        ("GPUs at once", job.resources.gpu_count if several else None),
        ("VRAM", "unknown" if vram is None else f"{vram:g} GB{' per GPU' if several else ''}"),
        ("Most VRAM used", None if peak is None else f"{peak / 1024:.1f} GB"),
        ("Worker", job.resources.worker),
        ("Placement", None if job.resources.placement == "any" else job.resources.placement),
        ("Exclusive", "yes" if job.resources.exclusive else None),
        ("Created", job.created_at),
        ("Started", job.started_at),
        ("Finished", job.finished_at),
        ("Next attempt", job.retry_at),
    ]
    if attempt := job.latest_attempt:
        fields += [
            ("Attempt", f"{attempt.attempt_number} of up to {job.execution.retries + 1}"),
            ("Assigned GPU", ", ".join(attempt.gpu_uuids) or attempt.gpu_uuid),
            ("Runs on", attempt.worker),
            ("PID", attempt.pid),
            ("Exit code", attempt.exit_code),
        ]
    print_fields(fields)
