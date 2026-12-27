"""Named API keys, and the record of who changed what."""

import hashlib
import secrets
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final

from gpuqueue.constants import DEFAULT_PAGE_SIZE
from gpuqueue.database import Database, Page
from gpuqueue.domain import ApiKey, AuditRecord, Principal, Role
from gpuqueue.domain.access import validate_key_name
from gpuqueue.exceptions import AuthenticationError, DatabaseError, InvalidKeyError
from gpuqueue.logging import get_logger

KEY_PREFIX: Final = "gqk_"
"""Makes a leaked key recognisable."""

_USE_RECORDED_EVERY: Final = timedelta(minutes=1)

_log = get_logger("access")


class AccessManager:
    """The key in ``security.api_key_file`` is not among these; it works without the database."""

    def __init__(
        self, database: Database, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._database = database
        self._clock = clock
        self._lock = threading.Lock()
        self._used: dict[str, datetime] = {}

    def add(
        self, name: str, role: Role, *, valid_for: timedelta | None = None
    ) -> tuple[ApiKey, str]:
        """Create a key and return it. It is not stored and cannot be shown again."""
        try:
            validate_key_name(name)
        except ValueError as exc:
            raise InvalidKeyError(f"The key was not added: {exc}.") from None
        secret, now = _new_key(), self._clock()
        with self._database.write() as uow:
            key = uow.keys.add(
                name,
                key_hash=_hash(secret),
                role=role,
                now=now,
                expires_at=None if valid_for is None else now + valid_for,
            )
        return key, secret

    def renew(self, name: str, *, valid_for: timedelta | None = None) -> tuple[ApiKey, str]:
        """Replace a key. The old one stops working at once; role and jobs stay."""
        secret, now = _new_key(), self._clock()
        with self._database.write() as uow:
            key = uow.keys.replace(
                name,
                key_hash=_hash(secret),
                expires_at=None if valid_for is None else now + valid_for,
            )
        return key, secret

    def remove(self, name: str) -> None:
        with self._database.write() as uow:
            uow.keys.remove(name)

    def list(self) -> Sequence[ApiKey]:
        with self._database.read() as uow:
            return uow.keys.list()

    def authenticate(self, secret: str) -> Principal:
        """Return whose key this is."""
        # Finding it by hash leaks no useful timing, as the key is long and random.
        with self._database.read() as uow:
            key = uow.keys.find_by_hash(_hash(secret))
        if key is None:
            raise AuthenticationError
        now = self._clock()
        if key.expires_at is not None and key.expires_at <= now:
            raise AuthenticationError(f"The API key '{key.name}' has expired.")
        self._record_use(key, now)
        return Principal(key.name, key.role)

    def _record_use(self, key: ApiKey, now: datetime) -> None:
        with self._lock:
            last = self._used.get(key.name, key.last_used_at)
            if last is not None and now - last < _USE_RECORDED_EVERY and last >= key.created_at:
                return
            self._used[key.name] = now
        try:
            with self._database.write() as uow:
                uow.keys.record_use(key.name, now=now)
        except DatabaseError as exc:
            # Only information, so not a reason to refuse the request.
            _log.warning("access.use_not_recorded", error_code=exc.code, error=exc.message)

    def record(
        self,
        principal: Principal,
        action: str,
        target: str | None = None,
        *,
        request_id: str | None = None,
    ) -> None:
        """Keep who did what. Called after a change, which stands even if this fails."""
        _log.info(
            "access.changed",
            actor=principal.name,
            role=principal.role.value,
            action=action,
            target=target,
        )
        try:
            with self._database.write() as uow:
                uow.audit.append(
                    actor=principal.name,
                    role=principal.role,
                    action=action,
                    target=target,
                    request_id=request_id,
                    now=self._clock(),
                )
        except DatabaseError as exc:
            _log.error("access.audit_failed", action=action, error_code=exc.code, error=exc.message)

    def list_audit(
        self,
        *,
        actor: str | None = None,
        action: str | None = None,
        target: str | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> Page[AuditRecord]:
        """Return changes, newest first."""
        with self._database.read() as uow:
            return uow.audit.list(
                actor=actor, action=action, target=target, limit=limit, offset=offset
            )


def _new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()
