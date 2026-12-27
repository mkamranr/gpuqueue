"""Passing events from the database to notifiers."""

import threading
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Final

from gpuqueue.config import NotifierConfig
from gpuqueue.database import Database, StoredEvent
from gpuqueue.exceptions import NotFoundError
from gpuqueue.logging import get_logger
from gpuqueue.metrics import RuntimeMetrics
from gpuqueue.notifications.base import Notification, Notifier, UndeliverableError
from gpuqueue.periodic import PeriodicThread

_BATCH: Final = 100
_FIRST_DELAY_SECONDS: Final = 2.0
_MAX_DELAY_SECONDS: Final = 300.0

_log = get_logger("notifications")


class NotificationSender:
    """Gives one notifier every event it wants, in order, at least once.

    It reads the events that are stored anyway, and stores how far it has got. Hence nothing is
    lost if the daemon stops, and a slow receiver never holds up jobs.
    """

    def __init__(
        self,
        name: str,
        notifier: Notifier,
        config: NotifierConfig,
        *,
        database: Database,
        metrics: RuntimeMetrics,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        interval_seconds: float = 1,
    ) -> None:
        self._name = name
        self._notifier = notifier
        self._config = config
        self._database = database
        self._metrics = metrics
        self._clock = clock
        self._monotonic = monotonic
        self._setting = f"notifications.{name}.last_event"
        self._position: int | None = None
        self._failures = 0
        self._not_before = 0.0
        self._stopping = threading.Event()
        self._thread = PeriodicThread(
            f"notifier-{name}",
            self.send_pending,
            interval_seconds=interval_seconds,
            on_exit=self._close,
        )

    def start(self) -> None:
        # Now, not on the thread, so that nothing that happens from here on is missed.
        self._position = self._find_position()
        self._stopping.clear()
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._thread.stop(timeout_seconds=5)

    def send_pending(self) -> None:
        """Pass on what has happened since the last call."""
        if self._position is None:
            self._position = self._find_position()
        while not self._stopping.is_set() and self._monotonic() >= self._not_before:
            with self._database.read() as uow:
                end = uow.events.last_position()
                found = uow.events.list_after(
                    self._position, types=self._config.events, limit=_BATCH
                )
            if not found:
                self._position = end  # So that uninteresting events are not read again.
                return
            for item in found:
                notification = _describe(item)
                if self._stopping.is_set() or not self._send(notification):
                    return
                with self._database.write() as uow:
                    uow.settings.set(self._setting, notification.id, now=self._clock())
                self._position = item.position

    def _find_position(self) -> int:
        """Return where to continue. A new notifier starts now, not with old events."""
        with self._database.write() as uow:
            position: int | None = None
            with suppress(NotFoundError):
                last_event = uow.settings.get(self._setting)
                # Nothing had happened yet when the notifier was added, so everything counts.
                position = 0 if last_event is None else uow.events.position_of(last_event)
            if position is None:
                position = uow.events.last_position()
                uow.settings.set(self._setting, uow.events.id_at(position), now=self._clock())
        return position

    def _send(self, notification: Notification) -> bool:
        """Return whether it is settled, which includes giving up."""
        age = (self._clock() - notification.created_at).total_seconds()
        if age > self._config.max_age_hours * 3600:
            self._drop(notification, "it is too old")
            return True
        try:
            self._notifier.notify(notification)
        except UndeliverableError as exc:
            self._drop(notification, str(exc))
        except Exception as exc:
            delay = min(_FIRST_DELAY_SECONDS * 2.0 ** min(self._failures, 32), _MAX_DELAY_SECONDS)
            self._failures += 1
            self._not_before = self._monotonic() + delay
            self._metrics.notification(self._name, "failed")
            _log.warning(
                "notification.failed",
                notifier=self._name,
                job_id=notification.job_id,
                job_event=notification.event,
                error=str(exc) or type(exc).__name__,
                retry_in_seconds=delay,
            )
            return False
        else:
            self._metrics.notification(self._name, "delivered")
        self._failures = 0
        return True

    def _drop(self, notification: Notification, reason: str) -> None:
        self._metrics.notification(self._name, "dropped")
        _log.error(
            "notification.dropped",
            notifier=self._name,
            job_id=notification.job_id,
            job_event=notification.event,
            error=reason,
        )

    def _close(self) -> None:
        self._notifier.close()


def _describe(item: StoredEvent) -> Notification:
    event, job, attempt = item.event, item.job, item.attempt
    return Notification(
        id=event.id,
        event=event.event_type.value,
        created_at=event.created_at,
        job_id=job.id,
        job_name=job.spec.name,
        job_status=job.status.value,
        group=job.spec.group,
        submitted_by=job.submitted_by,
        attempt_number=attempt.attempt_number if attempt else None,
        error_message=attempt.error_message if attempt else None,
        details=event.payload,
    )
