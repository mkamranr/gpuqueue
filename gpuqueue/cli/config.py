"""``gpuqueue config`` commands."""

import json

import typer
import yaml

from gpuqueue.cli.support import ConfigOption, OutputFormat, OutputOption, report_errors
from gpuqueue.config import load_settings

app = typer.Typer(no_args_is_help=True, help="Inspect configuration.")


@app.callback()
def _group() -> None:
    """Inspect configuration."""


@app.command()
def show(config: ConfigOption = None, output: OutputOption = OutputFormat.TEXT) -> None:
    """Print the effective configuration."""
    # Settings holds only the location of the API key, and database URLs with credentials are
    # refused. Credentials added later must use SecretStr, which model_dump(mode="json") masks.
    with report_errors():
        values = load_settings(config).model_dump(mode="json")
    if output is OutputFormat.JSON:
        typer.echo(json.dumps(values, indent=2))
    else:
        typer.echo(yaml.safe_dump(values, sort_keys=False), nl=False)
