"""``gpuqueue worker`` commands."""

import shlex
import sys
from typing import Annotated

import typer
from pydantic import BaseModel

from gpuqueue import __version__
from gpuqueue.cli.support import (
    ConfigOption,
    EndpointOption,
    ExitCode,
    OutputFormat,
    OutputOption,
    connect,
    fail,
    print_fields,
    print_json,
    print_table,
    report_errors,
)
from gpuqueue.config import load_settings
from gpuqueue.sdk.models import Worker, WorkerToken

app = typer.Typer(no_args_is_help=True, help="Run jobs on other machines.")

WorkerName = Annotated[str, typer.Argument(metavar="NAME")]


class _Workers(BaseModel):
    """The same shape as the API returns."""

    items: list[Worker]


@app.command("list")
def list_workers(
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """List the machines that run jobs for this daemon."""
    with connect(endpoint, config) as queue:
        workers = queue.list_workers()
    if output is OutputFormat.JSON:
        print_json(_Workers(items=workers))
        return
    print_table(
        ("NAME", "STATE", "GPUS", "JOBS", "HOST", "VERSION", "LAST SEEN", "PROBLEM"),
        [
            (
                worker.name,
                _state(worker),
                worker.gpu_count,
                worker.active_attempts,
                worker.capabilities and worker.capabilities.hostname,
                worker.capabilities and worker.capabilities.version,
                worker.last_seen_at,
                worker.detail,
            )
            for worker in workers
        ],
    )


@app.command()
def inspect(
    name: WorkerName,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Show one worker."""
    with connect(endpoint, config) as queue:
        _print_worker(queue.get_worker(name), output)


@app.command()
def add(
    name: WorkerName,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Register another machine, and print the token it needs to join."""
    with connect(endpoint, config) as queue:
        _print_token(queue.add_worker(name), output)


@app.command("renew-token")
def renew_token(
    name: WorkerName,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Replace a worker's token, for example because it leaked. The old one stops working."""
    with connect(endpoint, config) as queue:
        _print_token(queue.renew_worker_token(name), output)


@app.command()
def enable(
    name: WorkerName,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Assign jobs to a worker again."""
    with connect(endpoint, config) as queue:
        _print_worker(queue.enable_worker(name), output)


@app.command()
def disable(
    name: WorkerName,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Stop assigning jobs to a worker. Jobs already assigned to it continue."""
    with connect(endpoint, config) as queue:
        _print_worker(queue.disable_worker(name), output)


@app.command()
def remove(
    name: WorkerName,
    force: Annotated[
        bool,
        typer.Option(
            help="Also if it has jobs, which become INTERRUPTED. Only if you know that nothing "
            "runs there any more."
        ),
    ] = False,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
) -> None:
    """Remove a worker. Its token stops working."""
    with connect(endpoint, config) as queue:
        queue.remove_worker(name, force=force)
    typer.echo("Removed.")


@app.command()
def join(
    address: Annotated[str, typer.Argument(help="Of the daemon, like https://gpu.example.com.")],
    config: ConfigOption = None,
) -> None:
    """Make this machine a worker. Asks for the token, or reads it from stdin."""
    from gpuqueue.workers.client import DaemonClient
    from gpuqueue.workers.credentials import WorkerCredentials, check_endpoint, save_credentials

    with report_errors():
        settings = load_settings(config).worker
        endpoint = check_endpoint(address, settings)
        # Not an option: other users could see it in the process list, and shells keep history.
        interactive = sys.stdin.isatty()
        text = typer.prompt("Token", hide_input=True) if interactive else sys.stdin.readline()
        token = text.strip()
        if not token.isascii() or not token.isprintable() or not token:
            fail("The token is missing or contains invalid characters.", ExitCode.USAGE)
        credentials = WorkerCredentials(endpoint, token)
        with DaemonClient(credentials, settings) as client:
            identity = client.identify()
        save_credentials(settings.credentials_file, credentials)
    typer.echo(f"This machine is now worker '{identity.name}'. Start it with: gpuqueue worker run")


@app.command()
def run(config: ConfigOption = None) -> None:
    """Run jobs for the daemon that this machine has joined, in the foreground."""
    from gpuqueue.hardware import create_provider
    from gpuqueue.logging import configure_logging
    from gpuqueue.workers.agent import run_worker
    from gpuqueue.workers.client import DaemonClient
    from gpuqueue.workers.credentials import load_credentials

    with report_errors():
        settings = load_settings(config)
        configure_logging(settings.logging)
        with DaemonClient(load_credentials(settings.worker), settings.worker) as client:
            run_worker(settings, client, create_provider(settings.gpu))


def _print_token(result: WorkerToken, output: OutputFormat) -> None:
    if output is OutputFormat.JSON:
        print_json(result)
        return
    typer.echo(result.token)
    typer.echo(
        "\nThis token is shown only once. On the other machine, install GPUQueue "
        f"{__version__} and run:\n"
        "  gpuqueue worker join ADDRESS_OF_THIS_DAEMON\n"
        "  gpuqueue worker run\n"
        f"Then submit with: gpuqueue submit --worker {shlex.quote(result.worker.name)} ...",
        err=True,
    )


def _print_worker(worker: Worker, output: OutputFormat) -> None:
    if output is OutputFormat.JSON:
        print_json(worker)
        return
    machine = worker.capabilities
    memory = machine.memory_mb if machine else None
    print_fields(
        [
            ("Name", worker.name),
            ("State", _state(worker)),
            ("Problem", worker.detail),
            ("GPUs", worker.gpu_count),
            ("Jobs", worker.active_attempts),
            ("Host", machine and machine.hostname),
            ("Platform", machine and machine.platform),
            ("CPUs", machine and machine.cpu_count),
            ("Memory", None if memory is None else f"{memory / 1024:.0f} GB"),
            ("GPU driver", worker.gpu_driver_version),
            ("GPUQueue", machine and machine.version),
            ("Added", worker.created_at),
            ("Last seen", worker.last_seen_at),
        ]
    )


def _state(worker: Worker) -> str:
    return worker.status if worker.enabled else f"{worker.status}, disabled"
