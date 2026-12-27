"""Alembic environment.

The daemon passes its own connection. The ``alembic`` command line, used during development, has
none, so it falls back to the database named by the GPUQueue configuration.
"""

from typing import Any, Literal

from alembic import context
from sqlalchemy import Connection

from gpuqueue.config import load_settings
from gpuqueue.database.base import Base, UTCDateTime
from gpuqueue.database.engine import create_database_engine
from gpuqueue.database.models import JobRow

# Importing the models is what registers their tables.
target_metadata = JobRow.metadata
assert target_metadata is Base.metadata  # noqa: S101


def _render_item(kind: str, item: Any, _autogen_context: object) -> str | Literal[False]:
    # Migrations must not depend on application types, which can change after they are written.
    return "sa.DateTime()" if kind == "type" and isinstance(item, UTCDateTime) else False


def _run(connection: Connection) -> None:
    # Batch mode: SQLite cannot alter most column properties in place.
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
        render_item=_render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("Offline (--sql) migrations are not supported.")

provided: Connection | None = context.config.attributes.get("connection")
if provided is not None:
    _run(provided)
else:
    engine = create_database_engine(load_settings().database)
    with engine.begin() as own_connection:
        _run(own_connection)
    engine.dispose()
