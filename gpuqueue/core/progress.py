"""Credentials that let a workload report its own progress and do nothing else."""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from typing import Final, Self

from gpuqueue.database import Database

_SETTING: Final = "progress_token_secret"


class ProgressTokens:
    """Issues one token per attempt.

    Tokens are derived from a secret, so none are stored. The daemon keeps the secret when it
    restarts, because jobs on workers carry on meanwhile. That an attempt is still in progress is
    for the caller to check.
    """

    def __init__(self, secret: str | None = None) -> None:
        self._secret = (secret or secrets.token_hex(32)).encode()

    @classmethod
    def load(cls, database: Database) -> Self:
        """Use the secret in the database, creating it the first time."""
        with database.write() as uow:
            stored = uow.settings.all().get(_SETTING)
            if stored is None:
                stored = secrets.token_hex(32)
                uow.settings.set(_SETTING, stored, now=datetime.now(UTC))
        return cls(str(stored))

    def issue(self, attempt_id: str) -> str:
        return hmac.new(self._secret, attempt_id.encode(), hashlib.sha256).hexdigest()

    def is_valid(self, token: str, attempt_id: str) -> bool:
        return hmac.compare_digest(token.encode(), self.issue(attempt_id).encode())
