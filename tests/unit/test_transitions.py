"""The tables below restate the specification so that changing the code alone fails the test."""

import itertools

import pytest

from gpuqueue.domain import AttemptStatus, JobStatus, ReservationStatus
from gpuqueue.domain.enums import (
    ensure_attempt_transition,
    ensure_job_transition,
    ensure_reservation_transition,
)
from gpuqueue.exceptions import InvalidTransitionError

SPECIFIED = [
    "QUEUED->WAITING",
    "QUEUED->SCHEDULED",
    "QUEUED->CANCELLED",
    "WAITING->SCHEDULED",
    "SCHEDULED->STARTING",
    "STARTING->RUNNING",
    "STARTING->FAILED",
    "RUNNING->COMPLETED",
    "RUNNING->FAILED",
    "RUNNING->CANCELLING",
    "RUNNING->TIMED_OUT",
    "CANCELLING->CANCELLED",
    "CANCELLING->FAILED",
    "FAILED->RETRY_WAIT",
    "TIMED_OUT->RETRY_WAIT",
    "INTERRUPTED->RETRY_WAIT",
    "RETRY_WAIT->QUEUED",
]
ADDED = [
    "WAITING->CANCELLED",
    "RETRY_WAIT->CANCELLED",
    "SCHEDULED->INTERRUPTED",
    "SCHEDULED->FAILED",
    "SCHEDULED->CANCELLING",
    "STARTING->CANCELLING",
    "STARTING->INTERRUPTED",
    "RUNNING->INTERRUPTED",
    "CANCELLING->INTERRUPTED",
]
PAUSING = [
    "QUEUED->PAUSED",
    "WAITING->PAUSED",
    "RETRY_WAIT->PAUSED",
    "RUNNING->PAUSING",
    "PAUSING->PAUSED",
    "PAUSING->RUNNING",
    "PAUSING->COMPLETED",
    "PAUSING->FAILED",
    "PAUSING->CANCELLING",
    "PAUSING->TIMED_OUT",
    "PAUSING->INTERRUPTED",
    "PAUSED->QUEUED",
    "PAUSED->CANCELLED",
]
JOB_ALLOWED = {*SPECIFIED, *ADDED, *PAUSING}
RESERVATION_ALLOWED = {
    "PENDING->ACTIVE",
    "PENDING->RELEASING",
    "PENDING->RELEASED",
    "ACTIVE->RELEASING",
    "ACTIVE->RELEASED",
    "RELEASING->RELEASED",
}

RESERVATION_PAIRS = list(itertools.product(ReservationStatus, repeat=2))


@pytest.mark.parametrize(("current", "target"), list(itertools.product(JobStatus, repeat=2)))
def test_job_transitions(current: JobStatus, target: JobStatus) -> None:
    if f"{current}->{target}" in JOB_ALLOWED:
        ensure_job_transition(current, target)
    else:
        with pytest.raises(InvalidTransitionError):
            ensure_job_transition(current, target)


@pytest.mark.parametrize(("current", "target"), list(itertools.product(AttemptStatus, repeat=2)))
def test_attempt_transitions_follow_the_job_table(
    current: AttemptStatus, target: AttemptStatus
) -> None:
    # A paused job goes on in a new attempt; the old one is over.
    if f"{current}->{target}" in JOB_ALLOWED and current is not AttemptStatus.PAUSED:
        ensure_attempt_transition(current, target)
    else:
        with pytest.raises(InvalidTransitionError):
            ensure_attempt_transition(current, target)


@pytest.mark.parametrize(("current", "target"), RESERVATION_PAIRS)
def test_reservation_transitions(current: ReservationStatus, target: ReservationStatus) -> None:
    if f"{current}->{target}" in RESERVATION_ALLOWED:
        ensure_reservation_transition(current, target)
    else:
        with pytest.raises(InvalidTransitionError):
            ensure_reservation_transition(current, target)


def test_terminal_statuses() -> None:
    assert {status.value for status in JobStatus if status.is_terminal} == {
        "COMPLETED",
        "FAILED",
        "CANCELLED",
        "TIMED_OUT",
        "INTERRUPTED",
    }
    assert {s.value for s in AttemptStatus if s.is_terminal} == {
        *(s.value for s in JobStatus if s.is_terminal),
        "PAUSED",
    }


def test_error_is_structured() -> None:
    with pytest.raises(InvalidTransitionError) as caught:
        ensure_job_transition(JobStatus.COMPLETED, JobStatus.RUNNING)
    assert caught.value.code == "INVALID_STATE_TRANSITION"
    assert caught.value.details == {
        "entity": "Job",
        "current": "COMPLETED",
        "target": "RUNNING",
    }
