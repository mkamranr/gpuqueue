"""``gpuqueue submit``."""

import os
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from pydantic import ValidationError

from gpuqueue.cli.support import (
    CommandAfterDashes,
    ConfigOption,
    EndpointOption,
    ExitCode,
    OutputFormat,
    OutputOption,
    connect,
    fail,
    print_json,
    trailing_command,
)
from gpuqueue.domain import JobSpec
from gpuqueue.sdk import GPUQueue


class SubmitCommand(CommandAfterDashes):
    usage = "[OPTIONS] {FILE | -- COMMAND...}"


def submit(
    ctx: typer.Context,
    file: Annotated[
        str | None, typer.Argument(metavar="[FILE]", help="Job file in YAML, or - for stdin.")
    ] = None,
    name: Annotated[str | None, typer.Option(help="Name to recognise the job by.")] = None,
    group: Annotated[
        str | None, typer.Option(help="Label for related jobs, for quotas and --placement.")
    ] = None,
    working_dir: Annotated[
        Path | None,
        typer.Option(help="Where to run. Defaults to the current directory for a COMMAND."),
    ] = None,
    gpu: Annotated[
        str | None, typer.Option(help="auto, an index, a UUID, or several separated by commas.")
    ] = None,
    gpus: Annotated[
        int | None, typer.Option(min=1, help="How many GPUs to use at once. Default: 1.")
    ] = None,
    vram: Annotated[
        str | None,
        typer.Option(
            metavar="GB|auto",
            help="GPU memory needed, per GPU. auto: from earlier jobs with this name and group.",
        ),
    ] = None,
    cpu_cores: Annotated[int | None, typer.Option(help="CPU cores needed (advisory).")] = None,
    ram: Annotated[float | None, typer.Option(help="System memory in GB (advisory).")] = None,
    exclusive: Annotated[
        bool | None, typer.Option("--exclusive/--shared", help="Whether to use a GPU alone.")
    ] = None,
    placement: Annotated[
        str | None,
        typer.Option(help="Relative to the group: any, pack, spread, or separate."),
    ] = None,
    worker: Annotated[
        str | None,
        typer.Option(help="Machine to run on: a worker's name, local, or any."),
    ] = None,
    priority: Annotated[str | None, typer.Option(help="low, normal, high, or critical.")] = None,
    timeout: Annotated[
        int | None, typer.Option(help="Seconds the job may run before it is stopped.")
    ] = None,
    retries: Annotated[int | None, typer.Option(help="Extra attempts after a failure.")] = None,
    grace: Annotated[
        float | None, typer.Option(help="Seconds between SIGTERM and SIGKILL.")
    ] = None,
    pausable: Annotated[
        bool | None,
        typer.Option("--pausable/--not-pausable", help="Whether it saves its work when asked to."),
    ] = None,
    env: Annotated[
        list[str] | None,
        typer.Option(
            metavar="NAME[=VALUE]",
            help="Environment variable; repeatable. Without a value, the current one is used.",
        ),
    ] = None,
    idempotency_key: Annotated[
        str | None, typer.Option(help="Submitting again with the same key creates no second job.")
    ] = None,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Queue a job and print its ID.

    Describe it in a YAML file, or give a command after "--". Options override the file.
    """
    command = trailing_command(ctx)
    if (file is None) == (command is None):
        raise typer.BadParameter("give either a job file or a command after '--'")
    if idempotency_key is not None and not (
        idempotency_key.isascii() and idempotency_key.isprintable()
    ):
        raise typer.BadParameter("--idempotency-key must consist of printable ASCII characters")

    if file is not None:
        job = _read_file(file)
    else:
        job = {"command": command, "working_dir": str(Path.cwd())}
    _override(
        job,
        {
            "name": name,
            "group": group,
            "working_dir": None if working_dir is None else os.path.abspath(working_dir),
            "priority": priority,
        },
    )
    _override_section(
        job,
        "resources",
        {
            "gpu": None if gpu is None else _parse_gpu(gpu),
            "gpu_count": gpus,
            "vram_gb": None if vram in (None, "auto") else _parse_vram(vram),
            "placement": placement,
            "worker": worker,
            "cpu_cores": cpu_cores,
            "system_ram_gb": ram,
            "exclusive": exclusive,
        },
    )
    _override_section(
        job,
        "execution",
        {
            "timeout_seconds": timeout,
            "retries": retries,
            "termination_grace_seconds": grace,
            "pausable": pausable,
        },
    )
    _override_section(job, "environment", dict(_parse_variable(item) for item in env or []))
    spec = _validate(job)

    if vram == "auto" and spec.name is None:
        raise typer.BadParameter("--vram auto needs a --name, to find earlier runs by")

    with connect(endpoint, config) as queue:
        values = spec.model_dump(mode="json")
        if vram == "auto":
            values["resources"]["vram_gb"] = _estimate(queue, spec)
        receipt = queue.submit(
            **values.pop("resources"),
            **values.pop("execution"),
            **values,
            idempotency_key=idempotency_key,
        )
    if output is OutputFormat.JSON:
        print_json(receipt)
    else:
        typer.echo(receipt.id)
        if command is not None and len(command) == 1 and " " in command[0]:
            typer.echo(
                "Note: the command is a single argument containing spaces. "
                "No shell splits it; leave out the quotes if you meant several arguments.",
                err=True,
            )


def _read_file(file: str) -> dict[str, Any]:
    try:
        text = sys.stdin.read() if file == "-" else Path(file).read_text(encoding="utf-8")
        data = yaml.safe_load(text)
    except (OSError, UnicodeDecodeError) as exc:
        fail(f"Cannot read job file '{file}': {exc}", ExitCode.USAGE)
    except yaml.YAMLError as exc:
        # Not the parser's own message, which quotes the file: it may contain credentials.
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        fail(f"'{file}' is not valid YAML{where}.", ExitCode.USAGE)
    if not isinstance(data, dict):
        fail(f"'{file}' must contain a mapping with at least 'command'.", ExitCode.USAGE)
    # A section whose entries are all commented out parses as None.
    return {str(key): value for key, value in data.items() if value is not None}


def _override(target: dict[str, Any], values: dict[str, Any]) -> None:
    target.update({key: value for key, value in values.items() if value is not None})


def _override_section(job: dict[str, Any], section: str, values: dict[str, Any]) -> None:
    current = job.get(section, {})
    if isinstance(current, dict):  # Otherwise validation reports it.
        job[section] = dict(current)
        _override(job[section], values)


def _parse_vram(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        raise typer.BadParameter("--vram must be a number of GB, or auto") from None


def _estimate(queue: GPUQueue, spec: JobSpec) -> float:
    estimate = queue.estimate_memory(spec.name or "", group=spec.group)
    if estimate.vram_gb is None:
        fail(
            f"Only {estimate.runs} completed jobs with this name and group have been measured, "
            "which is too few for an estimate. Give --vram as a number.",
            ExitCode.USAGE,
        )
    typer.echo(
        f"Reserving {estimate.vram_gb:g} GB, as the last {estimate.runs} runs used "
        f"up to {(estimate.highest_peak_mb or 0) / 1024:.1f} GB.",
        err=True,
    )
    return estimate.vram_gb


def _parse_gpu(text: str) -> str | int | list[str | int]:
    items = [
        int(item) if item.isascii() and item.isdigit() else item
        for item in (part.strip() for part in text.split(","))
    ]
    return items[0] if len(items) == 1 else items


def _parse_variable(item: str) -> tuple[str, str]:
    name, separator, value = item.partition("=")
    if separator:
        return name, value
    if name not in os.environ:
        raise typer.BadParameter(f"--env {name}: this variable is not set")
    return name, os.environ[name]


def _validate(job: dict[str, Any]) -> JobSpec:
    try:
        return JobSpec.model_validate(job)
    except ValidationError as exc:
        # Report locations and reasons only; input values could be sensitive.
        problems = [
            f"  - {'.'.join(str(part) for part in error['loc'])}: "
            f"{error['msg'].removeprefix('Value error, ')}"
            for error in exc.errors(include_url=False, include_context=False, include_input=False)
        ]
        fail("Invalid job:\n" + "\n".join(problems), ExitCode.USAGE)
