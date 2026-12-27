"""Database access: engine configuration, transactions, and migrations."""

import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from importlib import resources
from typing import Any, Final

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from gpuqueue.config import DatabaseConfig
from gpuqueue.database.repositories import UnitOfWork
from gpuqueue.exceptions import DatabaseError, DatabaseIntegrityError, MigrationError
from gpuqueue.logging import get_logger

_READ_ONLY: Final = "gpuqueue_read_only"

_log = get_logger("database")


def create_database_engine(config: DatabaseConfig) -> Engine:
    """Create an engine for the configured SQLite file, creating it with private permissions."""
    _prepare_file(config)
    # hide_parameters: driver errors would otherwise quote job environments and commands.
    engine = create_engine(
        config.url,
        hide_parameters=True,
        connect_args={"timeout": config.busy_timeout_ms / 1000},
    )

    @event.listens_for(engine, "connect")
    def _on_connect(connection: Any, _record: object) -> None:
        # Take transaction control away from sqlite3, whose implicit BEGIN is deferred.
        connection.isolation_level = None
        cursor = connection.cursor()
        try:
            _enable_wal(cursor, timeout_seconds=config.busy_timeout_ms / 1000)
            cursor.execute("PRAGMA foreign_keys = ON")
        finally:
            cursor.close()

    @event.listens_for(engine, "begin")
    def _on_begin(connection: Connection) -> None:
        # Writers lock up front. A deferred transaction that reads and then writes can fail with
        # SQLITE_BUSY regardless of the timeout, and could act on state that has since changed.
        if connection.get_execution_options().get(_READ_ONLY, False):
            connection.exec_driver_sql("PRAGMA query_only = ON")
            connection.exec_driver_sql("BEGIN")
        else:
            connection.exec_driver_sql("PRAGMA query_only = OFF")
            connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def _enable_wal(cursor: sqlite3.Cursor, *, timeout_seconds: float) -> None:
    """Switch to WAL mode, waiting for other connections.

    SQLite does not apply its busy timeout to this switch, so processes that open a new database at
    the same moment would otherwise fail at once with "database is locked".
    """
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            cursor.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            # The low byte is the primary code; the rest only qualifies it.
            busy = exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_BUSY
            if not busy or time.monotonic() >= deadline:
                raise
        time.sleep(0.01)


def _prepare_file(config: DatabaseConfig) -> None:
    path = config.path
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # SQLite gives its -wal and -shm files the permissions of the main file.
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.fstat(descriptor).st_mode & 0o077:
                os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)
    except OSError as exc:
        raise DatabaseError(f"Cannot open database file '{path}': {exc.strerror}.") from exc


class Database:
    """Owns the engine and hands out short-lived units of work.

    Never run or wait for a workload process inside a unit of work: a writer holds SQLite's only
    write lock until it exits.
    """

    def __init__(self, config: DatabaseConfig) -> None:
        self._engine = create_database_engine(config)
        self._reader = self._engine.execution_options(**{_READ_ONLY: True})

    @property
    def engine(self) -> Engine:
        return self._engine

    def write(self) -> AbstractContextManager[UnitOfWork]:
        """Read-write unit of work: commits on success, rolls back on any exception."""
        return self._unit_of_work(self._engine)

    def read(self) -> AbstractContextManager[UnitOfWork]:
        """Consistent read-only snapshot. Attempts to write raise :class:`DatabaseError`."""
        return self._unit_of_work(self._reader)

    @contextmanager
    def _unit_of_work(self, engine: Engine) -> Iterator[UnitOfWork]:
        with _translate_errors(), Session(engine) as session, session.begin():
            # Sessions connect lazily; connect now so that write() holds its lock from the start.
            session.connection()
            yield UnitOfWork(session)

    def migrate(self) -> None:
        """Upgrade the schema to the latest revision, atomically."""
        try:
            with self._engine.begin() as connection:
                config = _alembic_config()
                config.attributes["connection"] = connection
                before = MigrationContext.configure(connection).get_current_revision()
                command.upgrade(config, "head")
                after = MigrationContext.configure(connection).get_current_revision()
        except CommandError as exc:
            raise MigrationError(
                f"Cannot migrate the database: {exc} "
                "The database may have been created by a newer version of GPUQueue."
            ) from exc
        except SQLAlchemyError as exc:
            raise MigrationError(f"Cannot migrate the database: {_reason(exc)}") from exc
        if before != after:
            _log.info("database.migrated", from_revision=before, to_revision=after)

    def check(self) -> None:
        """Raise :class:`DatabaseError` unless the database is readable and fully migrated."""
        with _translate_errors(), self._reader.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
        head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
        if current != head:
            raise DatabaseError(
                "The database schema is not up to date.",
                details={"current_revision": current, "expected_revision": head},
            )

    def dispose(self) -> None:
        self._engine.dispose()


@contextmanager
def _translate_errors() -> Iterator[None]:
    try:
        yield
    except IntegrityError as exc:
        raise DatabaseIntegrityError(f"Constraint violated: {_reason(exc)}") from exc
    except SQLAlchemyError as exc:
        raise DatabaseError(f"Database operation failed: {_reason(exc)}") from exc


def _reason(exc: SQLAlchemyError) -> str:
    return str(getattr(exc, "orig", None) or exc)


def _alembic_config() -> Config:
    config = Config()
    location = str(resources.files("gpuqueue.database") / "migrations")
    config.set_main_option("script_location", location.replace("%", "%%"))
    return config
