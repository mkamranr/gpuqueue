"""Adding, changing, and removing workers on behalf of an operator."""

import hashlib
import secrets
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Final

from gpuqueue.database import Database
from gpuqueue.domain import Worker
from gpuqueue.domain.workers import validate_worker_name
from gpuqueue.exceptions import AuthenticationError, InvalidWorkerError
from gpuqueue.logging import get_logger
from gpuqueue.workers.hub import WorkerHub

TOKEN_PREFIX: Final = "gqw_"  # noqa: S105 - makes a leaked token recognisable
_NOT_A_WORKER: Final = "A valid worker token is required."

_log = get_logger("workers")


class WorkerStatus(StrEnum):
    NEW = "new"
    """It has never connected."""
    ONLINE = "online"
    OFFLINE = "offline"


@dataclass(frozen=True, slots=True)
class WorkerDetail:
    worker: Worker
    status: WorkerStatus
    gpu_count: int
    """How many of its GPUs have ever been seen."""
    active_attempts: int


class WorkerManager:
    def __init__(
        self,
        database: Database,
        hub: WorkerHub,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._database = database
        self._hub = hub
        self._clock = clock

    def add(self, name: str) -> tuple[WorkerDetail, str]:
        """Register a worker and return its token, which is not stored and cannot be shown again."""
        try:
            validate_worker_name(name)
        except ValueError as exc:
            raise InvalidWorkerError(f"The worker was not added: {exc}.") from None
        token = _new_token()
        with self._database.write() as uow:
            worker = uow.workers.register(name, token_hash=_hash(token), now=self._clock())
        self._hub.add(worker)
        _log.info("worker.added", worker=name)
        return self.get(name), token

    def renew_token(self, name: str) -> tuple[WorkerDetail, str]:
        """Replace a worker's token. The old one stops working at once."""
        token = _new_token()
        with self._database.write() as uow:
            uow.workers.set_token(name, token_hash=_hash(token))
        _log.info("worker.credential_replaced", worker=name)
        return self.get(name), token

    def authenticate(self, token: str) -> str:
        """Return the name of the worker that has this token."""
        # Finding it by hash leaks no useful timing, as the token is long and random.
        with self._database.read() as uow:
            worker = uow.workers.find_by_token_hash(_hash(token))
        if worker is None:
            raise AuthenticationError(_NOT_A_WORKER)
        return worker.name

    def list(self) -> Sequence[WorkerDetail]:
        with self._database.read() as uow:
            workers = uow.workers.list()
            gpus = Counter(device.worker for device in uow.gpus.list())
            active = Counter(attempt.worker for attempt in uow.attempts.list_in_progress())
        return [
            WorkerDetail(
                worker,
                WorkerStatus.ONLINE
                if self._hub.is_online(worker.name)
                else WorkerStatus.NEW
                if worker.last_seen_at is None
                else WorkerStatus.OFFLINE,
                gpus[worker.name],
                active[worker.name],
            )
            for worker in workers
        ]

    def get(self, name: str) -> WorkerDetail:
        with self._database.read() as uow:
            uow.workers.get(name)
        return next(item for item in self.list() if item.worker.name == name)

    def set_enabled(self, name: str, *, enabled: bool) -> WorkerDetail:
        """Allow or prevent new jobs on a worker. Those already assigned to it are not affected."""
        with self._database.write() as uow:
            uow.workers.set_enabled(name, enabled=enabled)
        self._hub.set_enabled(name, enabled=enabled)
        _log.info("worker.enabled" if enabled else "worker.disabled", worker=name)
        return self.get(name)

    def remove(self, name: str, *, force: bool = False) -> None:
        self._hub.remove(name, force=force)


def _new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
