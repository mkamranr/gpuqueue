"""What a notifier gets, and what it must do."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class Notification:
    """Something that happened to a job."""

    id: str
    """Of the event. The same one can arrive twice; it then has the same ID."""
    event: str
    """For example ``job.failed``."""
    created_at: datetime
    job_id: str
    job_name: str | None
    job_status: str
    """What it is now, which can be later than the event: ``RETRY_WAIT`` after a failure means that
    it will be tried again."""
    group: str | None
    submitted_by: str | None
    attempt_number: int | None
    error_message: str | None
    """Why the attempt did not succeed, if it did not."""
    details: Mapping[str, Any]
    """As in the job's events. What it contains depends on the event."""

    @property
    def summary(self) -> str:
        """Describe it in a few words, for people."""
        name = f"'{self.job_name}' ({self.job_id})" if self.job_name else self.job_id
        what = self.event.removeprefix("job.").replace("_", " ")
        again = self.job_status == "RETRY_WAIT" and self.event != "job.retry_scheduled"
        return (
            f"GPUQueue job {name}: {what}"
            + (", will be tried again" if again else "")
            + (f". {self.error_message}" if self.error_message else "")
        )


class UndeliverableError(Exception):
    """Raised by a notifier if trying again would be pointless."""


class Notifier(Protocol):
    """Passes events on. Each notifier has a thread of its own, on which everything is called."""

    def notify(self, notification: Notification) -> None:
        """Pass one event on, within some seconds.

        If this raises, the same event is tried again later, and those after it wait.
        ``UndeliverableError`` skips it instead. The message is logged, so it must not contain
        secrets.
        """
        ...

    def close(self) -> None:
        """Release resources. Called once, when the daemon stops."""
        ...
