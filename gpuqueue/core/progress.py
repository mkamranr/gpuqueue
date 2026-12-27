"""Credentials that let a workload report its own progress and do nothing else."""

import hashlib
import hmac
import secrets


class ProgressTokens:
    """Issues one token per attempt.

    Tokens are derived from a secret that only exists in this object, so none are stored and all
    become invalid when the daemon restarts. That an attempt is still in progress is for the caller
    to check.
    """

    def __init__(self) -> None:
        self._secret = secrets.token_bytes(32)

    def issue(self, attempt_id: str) -> str:
        return hmac.new(self._secret, attempt_id.encode(), hashlib.sha256).hexdigest()

    def is_valid(self, token: str, attempt_id: str) -> bool:
        return hmac.compare_digest(token.encode(), self.issue(attempt_id).encode())
