"""Domain enumerations and the state machines that govern them.

The transition tables here are the only definition of what is legal. The lifecycle service and the
repositories both consult them; nothing else decides whether a status may change.
"""

from collections.abc import Mapping
from enum import IntEnum, StrEnum
from types import MappingProxyType
from typing import Final

from gpuqueue.exceptions import InvalidTransitionError


class JobStatus(StrEnum):
    QUEUED = "QUEUED"
    WAITING = "WAITING"
    SCHEDULED = "SCHEDULED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    PAUSING = "PAUSING"
    """Asked to save its work and exit. It still runs, and may finish instead."""
    PAUSED = "PAUSED"
    CANCELLING = "CANCELLING"
    RETRY_WAIT = "RETRY_WAIT"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    INTERRUPTED = "INTERRUPTED"

    @property
    def is_terminal(self) -> bool:
        return self in TERMINAL_JOB_STATUSES


class AttemptStatus(StrEnum):
    """Job states that describe one execution (an attempt is never queued or retried)."""

    SCHEDULED = "SCHEDULED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    PAUSING = "PAUSING"
    PAUSED = "PAUSED"
    """Over: the job continues in another attempt, unlike the job itself."""
    CANCELLING = "CANCELLING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    INTERRUPTED = "INTERRUPTED"

    @property
    def is_terminal(self) -> bool:
        return self is AttemptStatus.PAUSED or JobStatus(self.value).is_terminal


class ReservationStatus(StrEnum):
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    RELEASING = "RELEASING"
    RELEASED = "RELEASED"

    @property
    def is_held(self) -> bool:
        """Whether the reservation still blocks capacity."""
        return self is not ReservationStatus.RELEASED


class JobPriority(IntEnum):
    """Named priorities. The numeric values are persisted; never renumber them."""

    LOW = 0
    NORMAL = 1
    HIGH = 2
    CRITICAL = 3

    @property
    def label(self) -> str:
        return self.name.lower()

    @classmethod
    def from_label(cls, label: str) -> "JobPriority":
        try:
            return cls[label.upper()]
        except KeyError:
            choices = ", ".join(member.label for member in cls)
            raise ValueError(f"priority must be one of: {choices}") from None


class Placement(StrEnum):
    """Which GPUs suit a job, given where other jobs of its group are."""

    ANY = "any"
    PACK = "pack"
    """Prefer GPUs that the group already uses."""
    SPREAD = "spread"
    """Prefer GPUs that the group does not use."""
    SEPARATE = "separate"
    """Never share a GPU with the group; wait instead."""


class LogStream(StrEnum):
    STDOUT = "stdout"
    STDERR = "stderr"


TERMINAL_JOB_STATUSES: Final = frozenset(
    {
        JobStatus.COMPLETED,
        JobStatus.FAILED,
        JobStatus.CANCELLED,
        JobStatus.TIMED_OUT,
        JobStatus.INTERRUPTED,
    }
)

# Section 9.2 of the specification. Entries marked (*) are not in its table but are required by
# other parts of it; docs/architecture.md explains each one. Pausing was added later, in 0.4.
JOB_TRANSITIONS: Final[Mapping[JobStatus, frozenset[JobStatus]]] = MappingProxyType(
    {
        JobStatus.QUEUED: frozenset(
            {JobStatus.WAITING, JobStatus.SCHEDULED, JobStatus.PAUSED, JobStatus.CANCELLED},
        ),
        JobStatus.WAITING: frozenset(
            {JobStatus.SCHEDULED, JobStatus.PAUSED, JobStatus.CANCELLED},  # (*) CANCELLED
        ),
        JobStatus.SCHEDULED: frozenset(
            {
                JobStatus.STARTING,
                JobStatus.FAILED,  # (*)
                JobStatus.CANCELLING,  # (*)
                JobStatus.INTERRUPTED,  # (*)
            }
        ),
        JobStatus.STARTING: frozenset(
            {
                JobStatus.RUNNING,
                JobStatus.FAILED,
                JobStatus.CANCELLING,  # (*)
                JobStatus.INTERRUPTED,  # (*)
            }
        ),
        JobStatus.RUNNING: frozenset(
            {
                JobStatus.COMPLETED,
                JobStatus.FAILED,
                JobStatus.PAUSING,
                JobStatus.CANCELLING,
                JobStatus.TIMED_OUT,
                JobStatus.INTERRUPTED,  # (*)
            }
        ),
        JobStatus.PAUSING: frozenset(
            {
                JobStatus.PAUSED,
                JobStatus.RUNNING,  # The request was withdrawn in time.
                JobStatus.COMPLETED,
                JobStatus.FAILED,
                JobStatus.CANCELLING,
                JobStatus.TIMED_OUT,
                JobStatus.INTERRUPTED,
            }
        ),
        JobStatus.PAUSED: frozenset({JobStatus.QUEUED, JobStatus.CANCELLED}),
        JobStatus.CANCELLING: frozenset(
            {JobStatus.CANCELLED, JobStatus.FAILED, JobStatus.INTERRUPTED},  # (*) INTERRUPTED
        ),
        JobStatus.RETRY_WAIT: frozenset(
            {JobStatus.QUEUED, JobStatus.PAUSED, JobStatus.CANCELLED},  # (*) CANCELLED
        ),
        JobStatus.FAILED: frozenset({JobStatus.RETRY_WAIT}),
        JobStatus.TIMED_OUT: frozenset({JobStatus.RETRY_WAIT}),
        JobStatus.INTERRUPTED: frozenset({JobStatus.RETRY_WAIT}),
        JobStatus.COMPLETED: frozenset(),
        JobStatus.CANCELLED: frozenset(),
    }
)

# An attempt follows the job's table, restricted to execution states.
ATTEMPT_TRANSITIONS: Final[Mapping[AttemptStatus, frozenset[AttemptStatus]]] = MappingProxyType(
    {
        status: frozenset(
            AttemptStatus(target.value)
            for target in JOB_TRANSITIONS[JobStatus(status.value)]
            if target.value in AttemptStatus and not status.is_terminal
        )
        for status in AttemptStatus
    }
)

# PENDING -> RELEASED covers a launch that never happened; ACTIVE -> RELEASED covers a process that
# exited by itself. Both still require the caller to have confirmed that nothing is running.
RESERVATION_TRANSITIONS: Final[Mapping[ReservationStatus, frozenset[ReservationStatus]]] = (
    MappingProxyType(
        {
            ReservationStatus.PENDING: frozenset(
                {
                    ReservationStatus.ACTIVE,
                    ReservationStatus.RELEASING,
                    ReservationStatus.RELEASED,
                }
            ),
            ReservationStatus.ACTIVE: frozenset(
                {ReservationStatus.RELEASING, ReservationStatus.RELEASED}
            ),
            ReservationStatus.RELEASING: frozenset({ReservationStatus.RELEASED}),
            ReservationStatus.RELEASED: frozenset(),
        }
    )
)


def ensure_job_transition(current: JobStatus, target: JobStatus) -> None:
    if target not in JOB_TRANSITIONS[current]:
        raise InvalidTransitionError("Job", current, target)


def ensure_attempt_transition(current: AttemptStatus, target: AttemptStatus) -> None:
    if target not in ATTEMPT_TRANSITIONS[current]:
        raise InvalidTransitionError("Attempt", current, target)


def ensure_reservation_transition(current: ReservationStatus, target: ReservationStatus) -> None:
    if target not in RESERVATION_TRANSITIONS[current]:
        raise InvalidTransitionError("Reservation", current, target)
