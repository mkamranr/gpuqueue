"""Who may do what."""

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

KEY_NAME_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"

MAIN_KEY: Final = "main"
"""What the key in ``security.api_key_file`` is called."""

ANONYMOUS: Final = "anonymous"
"""What everybody is called while authentication is disabled."""


class Role(StrEnum):
    """What a key allows. Each role includes those before it."""

    MONITOR = "monitor"
    """Only reading ``/metrics``, for a monitoring system."""
    VIEWER = "viewer"
    """Reading everything, including commands and output of jobs."""
    SUBMITTER = "submitter"
    """Submitting jobs, and changing the ones it submitted."""
    ADMIN = "admin"
    """Everything."""

    def includes(self, other: "Role") -> bool:
        ranks = list(Role)
        return ranks.index(self) >= ranks.index(other)


@dataclass(frozen=True, slots=True)
class Principal:
    """Whoever makes a request."""

    name: str
    role: Role

    def may_change_job_of(self, submitted_by: str | None) -> bool:
        if self.role is Role.ADMIN:
            return True
        return self.role.includes(Role.SUBMITTER) and submitted_by == self.name


@dataclass(frozen=True, slots=True)
class ApiKey:
    """A named key. The key itself is not stored."""

    name: str
    role: Role
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None


@dataclass(frozen=True, slots=True)
class AuditRecord:
    """Something that was changed, and by whom."""

    id: int
    at: datetime
    actor: str
    role: Role
    action: str
    target: str | None
    request_id: str | None


def validate_key_name(name: str) -> str:
    """Return ``name`` if a key may be called that."""
    if not re.fullmatch(KEY_NAME_PATTERN, name):
        raise ValueError(
            "a key's name must consist of up to 64 letters, digits, dots, hyphens, and "
            "underscores, and start with a letter or digit"
        )
    if name.lower() in (MAIN_KEY, ANONYMOUS):
        raise ValueError(f"'{name}' has a special meaning and cannot be a key's name")
    return name
