"""``gpuqueue submit``."""

import os
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from pydantic import ValidationError
from typer.core import TyperCommand

from gpuqueue.cli.support import (
    ConfigOption,
    EndpointOption,
    ExitCode,
    OutputFormat,
    OutputOption,
    connect,
    fail,
    print_json,
)
from gpuqueue.domain import JobSpec

_COMMAND = "gpuqueue.command"


class SubmitCommand(TyperCommand):
    """Keeps what follows ``--`` apart, so that it cannot be confused with a file name."""

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        if "--" in args:
            split = args.index("--")
            ctx.meta[_COMMAND] = args[split + 1 :]
            args = args[:split]
        return super().parse_args(ctx, args)

    def collect_usage_pieces(self, ctx: Any) -> list[str]:
        return ["[OPTIONS]", "{FILE | -- COMMAND...}"]


def submit(
    ctx: typer.Context,
    file: Annotated[
        str | None, typer.Argument(metavar="[FILE]", help="Job file in YAML, or - for stdin.")
    ] = None,
    name: Annotated[str | None, typer.Option(help="Name to recognise the job by.")] = None,
    working_dir: Annotated[
        Path | None,
        typer.Option(help="Where to run. Defaults to the current directory for a COMMAND."),
    ] = None,
    gpu: Annotated[
        str | None, typer.Option(help="auto, an index, a UUID, or several separated by commas.")
    ] = None,
    vram: Annotated[float | None, typer.Option(help="GPU memory needed, in GB.")] = None,
    cpu_cores: Annotated[int | None, typer.Option(help="CPU cores needed (advisory).")] = None,
    ram: Annotated[float | None, typer.Option(help="System memory in GB (advisory).")] = None,
    exclusive: Annotated[
        bool | None, typer.Option("--exclusive/--shared", help="Whether to use a GPU alone.")
    ] = None,
    priority: Annotated[str | None, typer.Option(help="low, normal, high, or critical.")] = None,
    timeout: Annotated[
        int | None, typer.Option(help="Seconds the job may run before it is stopped.")
    ] = None,
    retries: Annotated[int | None, typer.Option(help="Extra attempts after a failure.")] = None,
    grace: Annotated[
        float | None, typer.Option(help="Seconds between SIGTERM and SIGKILL.")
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
    command: list[str] | None = ctx.meta.get(_COMMAND)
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
            "working_dir": None if working_dir is None else os.path.abspath(working_dir),
            "priority": priority,
        },
    )
    _override_section(
        job,
        "resources",
        {
            "gpu": None if gpu is None else _parse_gpu(gpu),
            "vram_gb": vram,
            "cpu_cores": cpu_cores,
            "system_ram_gb": ram,
            "exclusive": exclusive,
        },
    )
    _override_section(
        job,
        "execution",
        {"timeout_seconds": timeout, "retries": retries, "termination_grace_seconds": grace},
    )
    _override_section(job, "environment", dict(_parse_variable(item) for item in env or []))
    spec = _validate(job)

    with connect(endpoint, config) as queue:
        values = spec.model_dump(mode="json")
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
