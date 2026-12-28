"""``gpuqueue plugin`` commands. They work on this machine, without the daemon."""

from datetime import UTC, datetime
from typing import Annotated

import typer
from pydantic import BaseModel

from gpuqueue.cli.support import (
    ConfigOption,
    ExitCode,
    OutputFormat,
    OutputOption,
    fail,
    print_fields,
    print_json,
    print_table,
    report_errors,
)
from gpuqueue.config import load_settings

app = typer.Typer(no_args_is_help=True, help="Inspect and try out plugins.")


class _Plugin(BaseModel):
    kind: str
    name: str
    package: str | None
    version: str | None


class _Plugins(BaseModel):
    items: list[_Plugin]


@app.command("list")
def list_plugins(output: OutputOption = OutputFormat.TEXT) -> None:
    """List what can be named in the configuration. Listing a plugin does not run it."""
    from gpuqueue import __version__
    from gpuqueue.extensions import HARDWARE_GROUP, NOTIFIER_GROUP, installed_plugins
    from gpuqueue.hardware import BUILTIN_BACKENDS
    from gpuqueue.notifications import BUILTIN_NOTIFIERS

    kinds = {HARDWARE_GROUP: "gpu.backend", NOTIFIER_GROUP: "notifications"}
    found = [
        *(
            _Plugin(kind=kinds[group], name=name, package="gpuqueue-scheduler", version=__version__)
            for group, names in (
                (HARDWARE_GROUP, BUILTIN_BACKENDS),
                (NOTIFIER_GROUP, BUILTIN_NOTIFIERS),
            )
            for name in names
        ),
        *(
            _Plugin(
                kind=kinds[item.group], name=item.name, package=item.package, version=item.version
            )
            for item in installed_plugins()
        ),
    ]
    if output is OutputFormat.JSON:
        print_json(_Plugins(items=found))
        return
    print_table(
        ("FOR", "NAME", "PACKAGE", "VERSION"),
        [(item.kind, item.name, item.package, item.version) for item in found],
    )


@app.command("test-notifier")
def try_notifier(
    name: Annotated[str, typer.Argument(help="As in the section 'notifications'.")],
    config: ConfigOption = None,
) -> None:
    """Send one invented event through a configured notifier."""
    from gpuqueue.notifications import Notification, create_notifier

    with report_errors():
        configured = load_settings(config).notifications
        if name not in configured:
            fail(f"The configuration has no notifier '{name}'.", ExitCode.CONFIGURATION)
        notifier = create_notifier(name, configured[name])
    try:
        notifier.notify(
            Notification(
                id="test",
                event="job.completed",
                created_at=datetime.now(UTC),
                job_id="test",
                job_name="This is only a test",
                job_status="COMPLETED",
                group=None,
                submitted_by=None,
                attempt_number=1,
                error_message=None,
                details={"test": True},
            )
        )
    except Exception as exc:
        fail(f"It was not sent: {exc or type(exc).__name__}.", ExitCode.ERROR)
    finally:
        notifier.close()
    typer.echo("Sent.")


@app.command("test-gpu")
def try_gpu(config: ConfigOption = None) -> None:
    """Read this machine's GPUs once with the configured backend."""
    from gpuqueue.exceptions import HardwareError
    from gpuqueue.hardware import create_provider

    with report_errors():
        settings = load_settings(config)
        provider = create_provider(settings.gpu)
        try:
            found = provider.discover()
            print_fields(
                [
                    ("Backend", settings.gpu.backend),
                    ("Driver", found.driver_version),
                    ("GPUs", len(found.devices)),
                    ("Problems", "; ".join(found.problems) or None),
                ]
            )
            for device in found.devices:
                typer.echo()
                try:
                    metrics = provider.get_metrics(device.uuid)
                except HardwareError as exc:
                    metrics = None
                    typer.echo(f"Error: {exc.message}", err=True)
                chosen = provider.job_environment([device.uuid])
                print_fields(
                    [
                        ("GPU", device.uuid),
                        ("Name", device.name),
                        ("Total memory (MB)", device.total_memory_mb),
                        ("Used memory (MB)", metrics and metrics.used_memory_mb),
                        ("Free memory (MB)", metrics and metrics.free_memory_mb),
                        ("Utilization (%)", metrics and metrics.gpu_utilization_percent),
                        ("Jobs get", " ".join(f"{key}={text}" for key, text in chosen.items())),
                    ]
                )
        finally:
            provider.close()
