"""``gpuqueue key`` and ``gpuqueue audit``."""

from enum import StrEnum
from typing import Annotated

import typer
from pydantic import BaseModel

from gpuqueue.cli.support import (
    ConfigOption,
    EndpointOption,
    OutputFormat,
    OutputOption,
    connect,
    print_fields,
    print_json,
    print_table,
)
from gpuqueue.sdk.models import Key, KeySecret

app = typer.Typer(no_args_is_help=True, help="Give others limited access to the daemon.")

KeyName = Annotated[str, typer.Argument(metavar="NAME")]
ExpiryOption = Annotated[
    float | None,
    typer.Option("--expires-in-days", min=0, help="By default it does not expire."),
]


class RoleChoice(StrEnum):
    """Repeated here, because the domain is slow to load."""

    MONITOR = "monitor"
    VIEWER = "viewer"
    SUBMITTER = "submitter"
    ADMIN = "admin"


class _Keys(BaseModel):
    """The same shape as the API returns."""

    items: list[Key]


@app.command("list")
def list_keys(
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """List the named keys. The daemon's main key is not among them."""
    with connect(endpoint, config) as queue:
        keys = queue.list_keys()
    if output is OutputFormat.JSON:
        print_json(_Keys(items=keys))
        return
    print_table(
        ("NAME", "ROLE", "CREATED", "EXPIRES", "LAST USED"),
        [(key.name, key.role, key.created_at, key.expires_at, key.last_used_at) for key in keys],
    )


@app.command()
def add(
    name: KeyName,
    role: Annotated[
        RoleChoice,
        typer.Option(
            help="monitor: only /metrics. viewer: also read everything. submitter: also submit "
            "jobs and change its own. admin: everything."
        ),
    ],
    expires_in_days: ExpiryOption = None,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Create an API key and print it."""
    with connect(endpoint, config) as queue:
        _print_secret(queue.add_key(name, role.value, expires_in_days=expires_in_days), output)


@app.command()
def renew(
    name: KeyName,
    expires_in_days: ExpiryOption = None,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Replace a key, for example because it leaked. The old one stops working."""
    with connect(endpoint, config) as queue:
        _print_secret(queue.renew_key(name, expires_in_days=expires_in_days), output)


@app.command()
def remove(
    name: KeyName,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
) -> None:
    """Remove a key. It stops working; jobs submitted with it carry on."""
    with connect(endpoint, config) as queue:
        queue.remove_key(name)
    typer.echo("Removed.")


@app.command()
def whoami(
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """Show which key is in use and what it allows."""
    with connect(endpoint, config) as queue:
        identity = queue.identity()
    if output is OutputFormat.JSON:
        print_json(identity)
    else:
        print_fields([("Key", identity.name), ("Role", identity.role)])


def audit(
    actor: Annotated[str | None, typer.Option(help="Only changes made with this key.")] = None,
    action: Annotated[str | None, typer.Option(help="Only this action, like job.cancel.")] = None,
    target: Annotated[str | None, typer.Option(help="Only changes of this ID or name.")] = None,
    limit: Annotated[int, typer.Option(min=1, max=500)] = 50,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    endpoint: EndpointOption = None,
    config: ConfigOption = None,
    output: OutputOption = OutputFormat.TEXT,
) -> None:
    """List who changed what, newest first."""
    with connect(endpoint, config) as queue:
        page = queue.audit(actor=actor, action=action, target=target, limit=limit, offset=offset)
    if output is OutputFormat.JSON:
        print_json(page)
        return
    print_table(
        ("TIME", "KEY", "ROLE", "ACTION", "TARGET"),
        [(item.at, item.actor, item.role, item.action, item.target) for item in page.items],
    )


def _print_secret(result: KeySecret, output: OutputFormat) -> None:
    if output is OutputFormat.JSON:
        print_json(result)
        return
    typer.echo(result.secret)
    use = (
        "It can only read /metrics."
        if result.key.role == RoleChoice.MONITOR
        else "Use it as the variable GPUQUEUE_API_KEY, or to sign in to the dashboard."
    )
    typer.echo(f"\nThis key is shown only once. Its role is '{result.key.role}'. {use}", err=True)
