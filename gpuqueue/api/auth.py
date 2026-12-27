"""API key authentication."""

import os
import secrets
import tempfile
from pathlib import Path
from typing import Annotated, Final
from urllib.parse import urlsplit

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from gpuqueue.api.dependencies import JobManagerDependency
from gpuqueue.config import is_loopback_host
from gpuqueue.exceptions import AuthenticationError, ConfigurationError

_MIN_KEY_LENGTH: Final = 32

_bearer = HTTPBearer(auto_error=False, description="The daemon's API key.")

_progress_bearer = HTTPBearer(
    auto_error=False,
    scheme_name="ProgressToken",
    description="The token a job receives as `GPUQUEUE_PROGRESS_TOKEN`.",
)


def load_or_create_api_key(path: Path) -> str:
    """Return the key stored at ``path``, generating one on first use."""
    try:
        if not path.exists():
            _create_key(path)
        if path.stat().st_mode & 0o077:
            raise ConfigurationError(
                f"API key file '{path}' is accessible to other users, so the key may be known to "
                "them. Delete the file to have a new key generated, or run chmod 600 on it if you "
                "trust the key."
            )
        key = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigurationError(f"Cannot use API key file '{path}': {exc}") from exc
    if len(key) < _MIN_KEY_LENGTH:
        raise ConfigurationError(
            f"The API key in '{path}' is shorter than {_MIN_KEY_LENGTH} characters."
        )
    return key


def _create_key(path: Path) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Complete the file before giving it its name, so that no partial key is ever visible.
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".api_key.")
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as file:
            file.write(secrets.token_urlsafe(32) + "\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def require_api_key(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    expected: str | None = request.app.state.api_key
    if expected is None:
        _require_local_client(request)  # Disabled by configuration.
        return
    given = credentials.credentials if credentials else ""
    if not secrets.compare_digest(given.encode(), expected.encode()):
        raise AuthenticationError


def _require_local_client(request: Request) -> None:
    """Keep web pages out when there is no key to do so.

    A page open in a browser on this machine can send requests here, either directly (it then has a
    foreign ``Origin``) or by pointing its own domain name at 127.0.0.1 (a foreign ``Host``).
    """
    hosts = [request.url.hostname]
    if (origin := request.headers.get("origin")) is not None:
        try:
            hosts.append(urlsplit(origin).hostname)
        except ValueError:
            hosts.append(None)
    if not all(host is not None and is_loopback_host(host) for host in hosts):
        raise AuthenticationError(
            "Authentication is disabled, so only requests addressed to localhost are accepted."
        )


def authenticate_attempt(
    job_id: str,
    jobs: JobManagerDependency,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_progress_bearer)],
) -> str:
    """Return the ID of the attempt that is reporting. The API key is not accepted here."""
    return jobs.authenticate_attempt(job_id, credentials.credentials if credentials else "")


ReportingAttempt = Annotated[str, Depends(authenticate_attempt)]
