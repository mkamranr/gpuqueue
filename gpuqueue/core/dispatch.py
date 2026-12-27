"""The boundary between deciding to run a job and running it."""

from typing import Protocol

from gpuqueue.domain import Job, JobAttempt


class Dispatcher(Protocol):
    """Takes responsibility for running scheduled attempts."""

    def dispatch(self, job: Job, attempt: JobAttempt) -> None:
        """Accept an attempt whose reservation is already committed, without waiting for it.

        Raise ``DispatchError`` only if it is certain that no process was started: the scheduler
        responds by releasing the reservation. After returning, the dispatcher owns the attempt and
        must bring it to a terminal state.
        """
        ...
