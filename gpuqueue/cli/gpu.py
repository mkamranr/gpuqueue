"""``gpuqueue gpu`` commands."""

import typer
from pydantic import BaseModel

from gpuqueue.cli.support import (
    GPUID,
    ConfigOption,
    EndpointOption,
    OutputFormat,
    OutputOption,
    connect,
    print_fields,
    print_json,
    print_table,
)
from gpuqueue.sdk.models import GPU

app = typer.Typer(no_args_is_help=True, help="Inspect and control GPUs.")


class _GPUs(BaseModel):
    """The same shape as the API returns."""

    items: list[GPU]


@app.command("list")
def list_gpus(
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """List every GPU ever detected."""
    with connect(endpoint, config) as queue:
        gpus = queue.list_gpus()
    if output is OutputFormat.JSON:
        print_json(_GPUs(items=gpus))
    else:
        print_gpus(gpus)


@app.command()
def inspect(
    gpu_uuid: GPUID,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Show one GPU."""
    with connect(endpoint, config) as queue:
        _print_gpu(queue.get_gpu(gpu_uuid), output)


@app.command()
def enable(
    gpu_uuid: GPUID,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Allow jobs on a GPU again."""
    with connect(endpoint, config) as queue:
        _print_gpu(queue.enable_gpu(gpu_uuid), output)


@app.command()
def disable(
    gpu_uuid: GPUID,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Stop assigning jobs to a GPU. Jobs already assigned to it continue."""
    with connect(endpoint, config) as queue:
        _print_gpu(queue.disable_gpu(gpu_uuid), output)


def print_gpus(gpus: list[GPU]) -> None:
    fleet = any(gpu.worker is not None for gpu in gpus)
    print_table(
        (
            *(("MACHINE",) if fleet else ()),
            "INDEX",
            "UUID",
            "NAME",
            "MEMORY USED",
            "RESERVED",
            "LOAD",
            "TEMP",
            "STATE",
        ),
        [
            (
                *((gpu.worker or "local",) if fleet else ()),
                gpu.index,
                gpu.uuid,
                gpu.name,
                _used(gpu),
                _reserved(gpu),
                _metric(gpu, "gpu_utilization_percent", "%"),
                _metric(gpu, "temperature_celsius", " C"),
                _state(gpu),
            )
            for gpu in gpus
        ],
    )


def _print_gpu(gpu: GPU, output: OutputFormat) -> None:
    if output is OutputFormat.JSON:
        print_json(gpu)
        return
    print_fields(
        [
            ("UUID", gpu.uuid),
            ("Machine", gpu.worker),
            ("Index", gpu.index),
            ("Name", gpu.name),
            ("State", _state(gpu)),
            ("Problem", gpu.telemetry.detail),
            ("Memory used", _used(gpu)),
            ("Reserved", f"{_reserved(gpu)} by {gpu.reservations.count} job(s)"),
            ("Load", _metric(gpu, "gpu_utilization_percent", "%")),
            ("Temperature", _metric(gpu, "temperature_celsius", " C")),
            ("Power", _metric(gpu, "power_watts", " W")),
            ("Measured", gpu.telemetry.sampled_at),
            ("Last seen", gpu.last_seen_at),
        ]
    )


def _metric(gpu: GPU, name: str, unit: str) -> str | None:
    value = getattr(gpu.telemetry.metrics, name, None)
    return None if value is None else f"{value:g}{unit}"


def _used(gpu: GPU) -> str:
    metrics = gpu.telemetry.metrics
    used = metrics.used_memory_mb if metrics else None
    return f"{'?' if used is None else used} / {gpu.total_memory_mb} MB"


def _reserved(gpu: GPU) -> str:
    suffix = " (exclusive)" if gpu.reservations.exclusive else ""
    return f"{gpu.reservations.declared_memory_mb} MB{suffix}"


def _state(gpu: GPU) -> str:
    """Return whether jobs may use the GPU and whether its metrics can be trusted."""
    state = "enabled" if gpu.enabled else "disabled"
    return state if gpu.telemetry.status == "ok" else f"{state}, telemetry {gpu.telemetry.status}"
