"""Commands that connect GPUQueue with other programs."""

import importlib.util
import sys
from pathlib import Path
from typing import Annotated

import typer

from gpuqueue.cli.support import (
    CommandAfterDashes,
    ConfigOption,
    EndpointOption,
    ExitCode,
    connect,
    fail,
    trailing_command,
)

ReadyTimeoutOption = Annotated[
    float, typer.Option(min=1, help="Seconds that the server may take to get ready.")
]


class WithServerCommand(CommandAfterDashes):
    usage = "[OPTIONS] -- SERVER... -- CLIENT..."


class ComfyUICommand(CommandAfterDashes):
    usage = "[OPTIONS] WORKFLOW... [-- COMFYUI_OPTIONS...]"


def with_server(
    ctx: typer.Context,
    ready: Annotated[
        str, typer.Option(help="Path that answers once the server is ready.")
    ] = "/health",
    ready_timeout: ReadyTimeoutOption = 1800,
) -> None:
    """Start a server, run a client against it, and stop the server. For use inside a job.

    In both commands, {port} and {url} are replaced by the address that the server must use, and
    {gpu_count} by the number of the job's GPUs. In SERVER, {gpu_fraction} is the job's share of the
    memory of its GPU.
    """
    from gpuqueue.integrations.server import IntegrationError, run_with_server

    commands = trailing_command(ctx) or []
    split = commands.index("--") if "--" in commands else 0
    server, client = commands[:split], commands[split + 1 :]
    if not server or not client:
        raise typer.BadParameter("give a server and a client command, each after a '--'")
    if not any("{port}" in argument or "{url}" in argument for argument in server):
        raise typer.BadParameter("the server command must contain {port}")
    try:
        code = run_with_server(server, client, ready_path=ready, timeout=ready_timeout)
    except IntegrationError as exc:
        fail(str(exc), ExitCode.ERROR)
    raise typer.Exit(code)


def comfyui(
    ctx: typer.Context,
    workflows: Annotated[
        list[Path], typer.Argument(metavar="WORKFLOW...", help="In ComfyUI's API format.")
    ],
    directory: Annotated[
        Path, typer.Option("--comfyui", envvar="COMFYUI_PATH", help="Where ComfyUI is installed.")
    ],
    python: Annotated[
        str | None,
        typer.Option(help="ComfyUI's Python. Default: the one in its .venv or venv, or python3."),
    ] = None,
    set_: Annotated[
        list[str] | None,
        typer.Option(
            "--set", metavar="NODE.INPUT=VALUE", help="Change an input, for example a seed."
        ),
    ] = None,
    output_dir: Annotated[
        Path | None, typer.Option(help="Where to save. Default: ComfyUI's output directory.")
    ] = None,
    ready_timeout: ReadyTimeoutOption = 600,
) -> None:
    """Run ComfyUI workflows without its web page. For use inside a job.

    What follows "--" is passed on to ComfyUI.
    """
    _require("websockets", extra="comfyui")
    from gpuqueue.integrations.comfyui import load_workflow, run_workflows, set_inputs
    from gpuqueue.integrations.server import IntegrationError

    try:
        loaded = [(path.name, load_workflow(path)) for path in workflows]
        for _, workflow in loaded:
            set_inputs(workflow, set_ or [])
        run_workflows(
            loaded,
            directory=directory,
            python=python,
            output_directory=output_dir,
            options=trailing_command(ctx) or [],
            timeout=ready_timeout,
            announce=lambda text: print(text, flush=True),
        )
    except IntegrationError as exc:
        fail(str(exc), ExitCode.ERROR)


def mcp(
    allow_changes: Annotated[
        bool,
        typer.Option(
            "--allow-changes",
            help="Also offer to submit, cancel, and retry jobs. "
            "Submitting means running any command as the daemon's user.",
        ),
    ] = False,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
) -> None:
    """Serve AI agents over the Model Context Protocol, on stdin and stdout."""
    _require("mcp", extra="mcp")
    from gpuqueue.integrations.mcp import create_server

    with connect(endpoint, config) as queue:
        create_server(queue, allow_changes=allow_changes).run()


def _require(module: str, *, extra: str) -> None:
    if importlib.util.find_spec(module) is None:
        fail(
            "This command needs an optional part of GPUQueue. "
            "In GPUQueue's source directory, run: "
            f'{sys.executable} -m pip install ".[{extra}]"',
            ExitCode.ERROR,
        )
