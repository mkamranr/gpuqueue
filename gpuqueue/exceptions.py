"""Exception hierarchy.

Every error GPUQueue raises deliberately derives from :class:`GPUQueueError` and carries a stable
machine-readable ``code``. Messages and details must never contain secrets: they are logged and
will be returned by the API.
"""

from collections.abc import Mapping
from typing import Any, ClassVar


class GPUQueueError(Exception):
    """Base class for all expected GPUQueue errors."""

    code: ClassVar[str] = "INTERNAL_ERROR"

    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = dict(details or {})


class DaemonAlreadyRunningError(GPUQueueError):
    """Another daemon controls the same database."""

    code = "DAEMON_ALREADY_RUNNING"


class AuthenticationError(GPUQueueError):
    """The request did not carry a valid credential."""

    code = "UNAUTHORIZED"

    def __init__(self, message: str = "A valid API key is required.") -> None:
        super().__init__(message)


class PermissionDeniedError(GPUQueueError):
    """The credential is valid but does not allow this."""

    code = "FORBIDDEN"


class ConfigurationError(GPUQueueError):
    """Configuration is missing, malformed, or unsafe."""

    code = "INVALID_CONFIGURATION"


class DomainError(GPUQueueError):
    """A domain rule was violated."""

    code = "DOMAIN_ERROR"


class InvalidTransitionError(DomainError):
    """The state machine does not allow the requested transition."""

    code = "INVALID_STATE_TRANSITION"

    def __init__(self, entity: str, current: str, target: str) -> None:
        super().__init__(
            f"{entity} cannot transition from {current} to {target}.",
            details={"entity": entity, "current": current, "target": target},
        )


class NotFoundError(DomainError):
    """A referenced record does not exist."""

    code = "NOT_FOUND"

    def __init__(self, entity: str, identifier: str) -> None:
        super().__init__(
            f"{entity} '{identifier}' was not found.",
            details={"entity": entity, "id": identifier},
        )


class InvalidJobError(DomainError):
    """A well-formed job violates this server's policy."""

    code = "INVALID_JOB"

    def __init__(self, problems: Mapping[str, str]) -> None:
        super().__init__(
            "The job was rejected: "
            + "; ".join(f"{field} {problem}" for field, problem in problems.items())
            + ".",
            details={
                "problems": [
                    {"field": field, "message": problem} for field, problem in problems.items()
                ]
            },
        )


class ConflictError(DomainError):
    """The operation conflicts with the current state of a record."""

    code = "CONFLICT"


class IdempotencyKeyReusedError(ConflictError):
    """An idempotency key was sent again with a different request."""

    code = "IDEMPOTENCY_KEY_REUSED"

    def __init__(self) -> None:
        super().__init__("This idempotency key was already used for a different job.")


class StaleStateError(ConflictError):
    """A record changed state between being read and being updated."""

    code = "STALE_STATE"

    def __init__(self, entity: str, identifier: str, expected: str, actual: str) -> None:
        super().__init__(
            f"{entity} '{identifier}' is {actual}, but the caller expected {expected}.",
            details={"entity": entity, "id": identifier, "expected": expected, "actual": actual},
        )


class ReservationConflictError(ConflictError):
    """A reservation would violate exclusivity or duplicate an existing one."""

    code = "RESERVATION_CONFLICT"


class InvalidKeyError(DomainError):
    """An API key cannot be created like this."""

    code = "INVALID_KEY"


class InvalidWorkerError(DomainError):
    """A worker cannot be registered like this."""

    code = "INVALID_WORKER"


class WorkerIncompatibleError(ConflictError):
    """The worker and the daemon do not understand each other."""

    code = "WORKER_INCOMPATIBLE"

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(
            "The worker and the daemon run versions of GPUQueue that do not work together. "
            "Install the same version on both.",
            details={"expected_protocol": expected, "actual_protocol": actual},
        )


class WorkerReplacedError(ConflictError):
    """Another process has since connected as the same worker."""

    code = "WORKER_REPLACED"

    def __init__(self, name: str) -> None:
        super().__init__(f"Another process has connected as worker '{name}' since.")


class WorkerElsewhereError(ConflictError):
    """A different machine connected as a worker that still has jobs."""

    code = "WORKER_ELSEWHERE"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"Worker '{name}' still has jobs on a different machine. Start it there. If that "
            "machine is gone, remove the worker by force and add it again."
        )


class DispatchError(GPUQueueError):
    """A scheduled attempt was not launched, and certainly has no process."""

    code = "DISPATCH_FAILED"


class DatabaseError(GPUQueueError):
    """The database could not complete an operation."""

    code = "DATABASE_ERROR"


class DatabaseIntegrityError(DatabaseError):
    """A database constraint rejected a write."""

    code = "DATABASE_INTEGRITY_ERROR"


class MigrationError(DatabaseError):
    """Schema migrations could not be applied."""

    code = "MIGRATION_ERROR"


class HardwareError(GPUQueueError):
    """A device could not be read."""

    code = "HARDWARE_ERROR"


class HardwareUnavailableError(HardwareError):
    """The whole GPU backend is unusable, for example because no driver is loaded."""

    code = "GPU_BACKEND_UNAVAILABLE"
