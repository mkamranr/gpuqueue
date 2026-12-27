"""Helpers shared by CLI commands."""

import os
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Annotated, Any, ClassVar, NoReturn

import typer
from pydantic import BaseModel
from typer.core import TyperCommand

from gpuqueue.config import load_settings
from gpuqueue.exceptions import ConfigurationError, GPUQueueError
from gpuqueue.sdk import (
    APIConnectionError,
    AuthenticationError,
    ConflictError,
    GPUQueue,
    GPUQueueClientError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    WaitTimeoutError,
)

_COMMAND = "gpuqueue.command"


class CommandAfterDashes(TyperCommand):
    """Keeps what follows the first ``--`` apart, so that it cannot be confused with arguments."""

    usage: ClassVar[str]

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        if "--" in args:
            split = args.index("--")
            ctx.meta[_COMMAND] = args[split + 1 :]
            args = args[:split]
        return super().parse_args(ctx, args)

    def collect_usage_pieces(self, ctx: Any) -> list[str]:
        return [self.usage]


def trailing_command(ctx: typer.Context) -> list[str] | None:
    command: list[str] | None = ctx.meta.get(_COMMAND)
    return command


class ExitCode(IntEnum):
    """Stable process exit codes, documented in docs/cli.md."""

    ERROR = 1
    USAGE = 2
    """Also produced by Typer itself."""
    CONFIGURATION = 3
    """Includes a missing or wrong API key, and one that does not allow the request."""
    UNAVAILABLE = 4
    NOT_FOUND = 5
    CONFLICT = 6
    JOB_UNSUCCESSFUL = 7
    WAIT_TIMEOUT = 8


_CLIENT_EXIT_CODES: tuple[tuple[type[GPUQueueClientError], ExitCode], ...] = (
    (InvalidRequestError, ExitCode.USAGE),
    (AuthenticationError, ExitCode.CONFIGURATION),
    (PermissionDeniedError, ExitCode.CONFIGURATION),
    (APIConnectionError, ExitCode.UNAVAILABLE),
    (NotFoundError, ExitCode.NOT_FOUND),
    (ConflictError, ExitCode.CONFLICT),
    (WaitTimeoutError, ExitCode.WAIT_TIMEOUT),
)


class OutputFormat(StrEnum):
    TEXT = "text"
    JSON = "json"


def _check_id(value: str) -> str:
    # Typically an unset variable in a script.
    if value.strip() in ("", ".", ".."):
        raise typer.BadParameter("must not be empty")
    return value


OutputOption = Annotated[OutputFormat, typer.Option("--output", "-o", help="Output format.")]
ConfigOption = Annotated[
    Path | None, typer.Option("--config", help="Configuration file of the daemon.")
]
EndpointOption = Annotated[
    str | None,
    typer.Option(
        "--endpoint",
        help="Address of the daemon. Defaults to $GPUQUEUE_ENDPOINT, else the configured one.",
    ),
]
JobID = Annotated[str, typer.Argument(metavar="JOB_ID", callback=_check_id)]
GPUID = Annotated[str, typer.Argument(metavar="GPU_UUID", callback=_check_id)]


@contextmanager
def report_errors() -> Iterator[None]:
    """Turn expected errors into a message on stderr and a stable exit code."""
    try:
        yield
    except GPUQueueError as exc:
        code = ExitCode.CONFIGURATION if isinstance(exc, ConfigurationError) else ExitCode.ERROR
        fail(exc.message, code)
    except GPUQueueClientError as exc:
        hint = ""
        if isinstance(exc, AuthenticationError):
            hint = "\nSet GPUQUEUE_API_KEY to the key in the daemon's API key file."
        elif isinstance(exc, APIConnectionError):
            hint = "\nIs the daemon running? Start it with: gpuqueue serve"
        code = next(
            (code for kind, code in _CLIENT_EXIT_CODES if isinstance(exc, kind)), ExitCode.ERROR
        )
        fail(f"{exc}{hint}", code)


def fail(message: str, code: ExitCode) -> NoReturn:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code)


@contextmanager
def connect(endpoint: str | None, config: Path | None) -> Iterator[GPUQueue]:
    """Open a client and report its errors.

    The key comes from ``GPUQUEUE_API_KEY``, else from the configured key file. The file's key is
    only sent to the configured daemon, never to another address given by the user.
    """
    with report_errors():
        address = endpoint or os.environ.get("GPUQUEUE_ENDPOINT")
        key = os.environ.get("GPUQUEUE_API_KEY")
        if not (address and key):
            settings = load_settings(config)
            local = settings.server.local_url
            address = (address or local).rstrip("/")
            if not key and address == local and settings.security.authentication_enabled:
                key = _read_key(settings.security.api_key_file)
        try:
            queue = GPUQueue(address, api_key=key)
        except ValueError as exc:
            raise ConfigurationError(f"Cannot connect: {exc}.") from None
        with queue:
            yield queue


def _read_key(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii")
    except FileNotFoundError:
        return None  # The daemon has not been started yet, or runs as another user.
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigurationError(
            f"Cannot read API key file '{path}': {exc}. Set GPUQUEUE_API_KEY instead."
        ) from None


def print_json(value: BaseModel) -> None:
    typer.echo(value.model_dump_json(indent=2))


def print_table(headings: Sequence[str], rows: Iterable[Sequence[object]]) -> None:
    lines = [list(headings), *([cell(value) for value in row] for row in rows)]
    widths = [max(map(len, column)) for column in zip(*lines, strict=True)]
    for line in lines:
        padded = (text.ljust(width) for text, width in zip(line, widths, strict=True))
        typer.echo("  ".join(padded).rstrip())


def print_fields(fields: Iterable[tuple[str, object]]) -> None:
    """Print those fields that have a value."""
    shown = [(label, cell(value)) for label, value in fields if value is not None]
    width = max(len(label) for label, _ in shown) + 1
    for label, text in shown:
        typer.echo(f"{label + ':':<{width}}  {text}")


def cell(value: object) -> str:
    """Format a value on one line. Names and messages must not be able to control the terminal."""
    if value is None:
        return "-"
    if isinstance(value, datetime):
        return value.astimezone().isoformat(sep=" ", timespec="seconds")
    return "".join(
        character if character.isprintable() else repr(character)[1:-1] for character in str(value)
    )
