"""Where a worker keeps the address of its daemon and its token."""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import httpx

from gpuqueue.config import WorkerConfig, is_loopback_host
from gpuqueue.exceptions import ConfigurationError


@dataclass(frozen=True, slots=True)
class WorkerCredentials:
    """Stored together, so that the token is never sent anywhere else."""

    endpoint: str
    token: str

    def __repr__(self) -> str:
        return f"WorkerCredentials(endpoint={self.endpoint!r})"


def check_endpoint(endpoint: str, config: WorkerConfig) -> str:
    """Return the daemon's address in its usual form. Raises ``ConfigurationError``."""
    try:
        url = httpx.URL(endpoint)
    except httpx.InvalidURL as exc:
        raise ConfigurationError(f"'{endpoint}' is not a valid address: {exc}.") from None
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ConfigurationError("The daemon's address must look like https://gpu.example.com.")
    if url.scheme == "http" and not is_loopback_host(url.host) and not config.allow_plain_http:
        raise ConfigurationError(
            f"'{endpoint}' is not encrypted, so anyone on the way could read the worker's token "
            "and run commands on this machine. Use https, an SSH tunnel, or a VPN. If the "
            "connection is inside a VPN, set worker.allow_plain_http to true."
        )
    return str(url).rstrip("/")


def save_credentials(path: Path, credentials: WorkerCredentials) -> None:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Complete the file before giving it its name. Only its owner can read it from the start.
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                json.dump({"endpoint": credentials.endpoint, "token": credentials.token}, file)
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise ConfigurationError(f"Cannot write worker credentials '{path}': {exc}") from exc


def load_credentials(config: WorkerConfig) -> WorkerCredentials:
    path = config.credentials_file
    try:
        if path.stat().st_mode & 0o077:
            raise ConfigurationError(
                f"'{path}' is accessible to other users, so the worker's token may be known to "
                "them. Replace it with 'gpuqueue worker renew-token' on the daemon's machine and "
                "'gpuqueue worker join' here."
            )
        data = json.loads(path.read_text(encoding="utf-8"))
        endpoint, token = str(data["endpoint"]), str(data["token"])
    except FileNotFoundError:
        raise ConfigurationError(
            "This machine is not a worker yet. Run 'gpuqueue worker add NAME' on the daemon's "
            "machine and then 'gpuqueue worker join ADDRESS' here."
        ) from None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigurationError(
            f"Cannot read worker credentials '{path}': {type(exc).__name__}."
        ) from None
    return WorkerCredentials(check_endpoint(endpoint, config), token)
