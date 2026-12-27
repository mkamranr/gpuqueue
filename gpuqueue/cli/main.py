"""``gpuqueue`` executable."""

import json
from typing import Annotated

import typer
from pydantic import BaseModel

from gpuqueue import __version__
from gpuqueue.cli import config as config_commands
from gpuqueue.cli import gpu as gpu_commands
from gpuqueue.cli import integrations
from gpuqueue.cli import jobs as job_commands
from gpuqueue.cli import keys as key_commands
from gpuqueue.cli import plugins as plugin_commands
from gpuqueue.cli import workers as worker_commands
from gpuqueue.cli.submit import SubmitCommand, submit
from gpuqueue.cli.support import (
    ConfigOption,
    EndpointOption,
    ExitCode,
    OutputFormat,
    OutputOption,
    connect,
    print_fields,
    print_json,
    report_errors,
)
from gpuqueue.config import load_settings
from gpuqueue.sdk.models import Health, SystemMetrics

app = typer.Typer(
    no_args_is_help=True,
    help="Every AI workload. One GPU scheduler.",
    pretty_exceptions_show_locals=False,
)
app.command(cls=SubmitCommand)(submit)
app.add_typer(job_commands.app, name="jobs")
app.add_typer(gpu_commands.app, name="gpu")
app.add_typer(worker_commands.app, name="worker")
app.add_typer(key_commands.app, name="key")
app.command()(key_commands.audit)
app.add_typer(plugin_commands.app, name="plugin")
app.add_typer(config_commands.app, name="config")
app.command(cls=integrations.ComfyUICommand)(integrations.comfyui)
app.command(cls=integrations.WithServerCommand)(integrations.with_server)
app.command()(integrations.mcp)


class _Status(BaseModel):
    health: Health
    metrics: SystemMetrics | None
    """``None`` if the daemon is not healthy enough to ask."""


@app.command()
def version(output: OutputOption = OutputFormat.TEXT) -> None:
    """Print the installed version."""
    typer.echo(
        json.dumps({"version": __version__})
        if output is OutputFormat.JSON
        else f"gpuqueue {__version__}"
    )


@app.command()
def serve(
    config: ConfigOption = None,
    host: Annotated[str | None, typer.Option(help="Address to bind.")] = None,
    port: Annotated[int | None, typer.Option(help="Port to bind.")] = None,
) -> None:
    """Run the daemon in the foreground."""
    # Imported here because the server is slow to load and no other command needs it.
    from gpuqueue.daemon import run_daemon
    from gpuqueue.logging import configure_logging

    with report_errors():
        settings = load_settings(config, overrides={"server": {"host": host, "port": port}})
        configure_logging(settings.logging)
        run_daemon(settings)


@app.command()
def status(
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Show the state of the daemon, its jobs, and its GPUs."""
    with connect(endpoint, config) as queue:
        health = queue.health()
        healthy = health.status == "ok"
        result = _Status(health=health, metrics=queue.system_metrics() if healthy else None)
        address = queue.endpoint
    if output is OutputFormat.JSON:
        print_json(result)
    else:
        _print_status(address, result)
    if not healthy:
        raise typer.Exit(ExitCode.UNAVAILABLE)


def _print_status(address: str, status: _Status) -> None:
    components = status.health.components
    fields: list[tuple[str, object]] = [
        ("Daemon", f"{status.health.status} ({address}, version {status.health.version})")
    ]
    for label, component in (
        ("Database", components.database),
        ("Scheduler", components.scheduler),
        ("GPU backend", components.gpu_backend),
    ):
        fields.append((label, ": ".join(filter(None, (component.status, component.detail)))))
    if status.metrics:
        counts = status.metrics.jobs_by_status.items()
        jobs = ", ".join(f"{count} {name}" for name, count in counts if count)
        fields.append(("Jobs", jobs or "none"))
    print_fields(fields)
    if status.metrics and status.metrics.gpus:
        typer.echo()
        gpu_commands.print_gpus(status.metrics.gpus)


def main() -> None:
    app()
