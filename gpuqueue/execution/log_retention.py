"""Deleting old logs."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final

from gpuqueue.database import Database
from gpuqueue.execution.log_capture import LogStore
from gpuqueue.logging import get_logger
from gpuqueue.periodic import PeriodicThread

_INTERVAL_SECONDS: Final = 3600

_log = get_logger("log_retention")


class LogJanitor:
    """Deletes the output of attempts that ended long ago. Jobs and their history are kept."""

    def __init__(
        self,
        database: Database,
        logs: LogStore,
        *,
        retention_days: float | None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """``retention_days=None`` keeps everything."""
        self._database = database
        self._logs = logs
        self._retention_days = retention_days
        self._clock = clock
        self._thread = PeriodicThread(
            "log_retention", self.clean_once, interval_seconds=_INTERVAL_SECONDS
        )

    def start(self) -> None:
        if self._retention_days is not None:
            self._thread.start()

    def stop(self) -> None:
        self._thread.stop(timeout_seconds=5)

    def clean_once(self) -> None:
        if self._retention_days is None:
            return
        with self._database.read() as uow:
            expired = uow.logs.list_finished_before(
                self._clock() - timedelta(days=self._retention_days)
            )
        deleted = 0
        for log in expired:
            try:
                self._logs.delete(log.file_path)
            except OSError as exc:
                _log.error("log.delete_failed", path=log.file_path, error=exc.strerror)
                continue
            # Afterwards, so that a file that could not be deleted is tried again.
            with self._database.write() as uow:
                uow.logs.delete(log.id)
            deleted += 1
        if deleted:
            _log.info("log.deleted", count=deleted)
