"""Typed configuration.

Sources, lowest to highest precedence: built-in defaults, YAML file, ``GPUQUEUE_*`` environment
variables, explicit overrides (CLI options).
"""

import ipaddress
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from gpuqueue.constants import (
    DEFAULT_API_KEY_FILE,
    DEFAULT_CONFIG_PATH,
    DEFAULT_DATABASE_URL,
    DEFAULT_HOST,
    DEFAULT_LOG_DIRECTORY,
    DEFAULT_PORT,
    DEFAULT_WORKER_CREDENTIALS_FILE,
    DEFAULT_WORKER_STATE_DIRECTORY,
    ENV_CONFIG_PATH,
    ENV_NESTED_DELIMITER,
    ENV_PREFIX,
)
from gpuqueue.domain.events import EventType
from gpuqueue.exceptions import ConfigurationError


def is_loopback_host(host: str) -> bool:
    """Return whether binding to ``host`` is only reachable from this machine."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        # Other hostnames may resolve anywhere, so treat them as remote.
        return False


def _expand_absolute(path: Path) -> Path:
    expanded = Path(os.path.expanduser(path))
    if not expanded.is_absolute():
        raise ValueError("must be an absolute path or start with '~/'")
    return expanded


ExpandedPath = Annotated[Path, AfterValidator(_expand_absolute)]


class _Section(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, validate_default=True, allow_inf_nan=False
    )


class ServerConfig(_Section):
    host: str = Field(default=DEFAULT_HOST, min_length=1)
    port: int = Field(default=DEFAULT_PORT, ge=1, le=65535)
    dashboard_enabled: bool = True

    @property
    def local_url(self) -> str:
        """The daemon's address as seen from this machine."""
        host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(self.host, self.host)  # noqa: S104
        return f"http://{f'[{host}]' if ':' in host else host}:{self.port}"


class DatabaseConfig(_Section):
    url: str = DEFAULT_DATABASE_URL
    busy_timeout_ms: int = Field(default=5000, ge=0)

    @field_validator("url")
    @classmethod
    def _normalise_url(cls, value: str) -> str:
        try:
            url = make_url(value)
        except ArgumentError:
            raise ValueError("is not a valid database URL") from None
        if url.get_backend_name() != "sqlite":
            raise ValueError("only sqlite:/// URLs are supported")
        if url.username or url.password or url.host:
            # SQLite has no use for them, and "config show" prints this value.
            raise ValueError("must not contain a host or credentials")
        database = os.path.expanduser(url.database or "")
        if not os.path.isabs(database):
            raise ValueError(
                "must name an absolute file path, for example "
                "sqlite:///~/gpuqueue.db or sqlite:////var/lib/gpuqueue/gpuqueue.db"
            )
        return url.set(database=database).render_as_string(hide_password=False)

    @property
    def path(self) -> Path:
        """Filesystem path of the SQLite database."""
        database = make_url(self.url).database
        assert database is not None  # noqa: S101 - guaranteed by _normalise_url
        return Path(database)


class QuotaConfig(_Section):
    """What the jobs of one group may hold at the same time."""

    max_jobs: int | None = Field(default=None, gt=0)
    max_gpus: int | None = Field(default=None, gt=0)
    """Counted per job: two jobs that share a GPU count as two."""
    max_vram_gb: float | None = Field(default=None, gt=0)


class SchedulerConfig(_Section):
    interval_ms: int = Field(default=500, gt=0)
    aging_enabled: bool = True
    aging_interval_seconds: float = Field(default=300, gt=0)
    max_aging_bonus: float = Field(default=3, ge=0)
    policy: Literal["backfill", "reserve", "strict"] = "backfill"
    reserve_after_seconds: float = Field(default=600, ge=0)
    quotas: dict[str, QuotaConfig] = Field(default_factory=dict)
    """By group. ``*`` applies to each group that is not listed, and to jobs without one."""
    default_worker: Literal["local", "any"] | None = None
    """Where jobs run that do not say. By default here, or anywhere if ``gpu.backend`` is none."""
    worker_timeout_seconds: float = Field(default=15, gt=0)
    """How long a worker may be silent before it counts as offline."""


class GPUConfig(_Section):
    backend: str = Field(default="nvidia", min_length=1)
    """``nvidia``, ``none``, or the name of a plugin."""
    options: dict[str, Any] = Field(default_factory=dict)
    """For a plugin."""
    telemetry_interval_seconds: float = Field(default=2, gt=0)
    safety_margin_gb: float = Field(default=1.5, ge=0)
    allow_unbounded_jobs: bool = False
    unbounded_min_free_gb: float = Field(default=8, gt=0)
    stale_telemetry_seconds: float = Field(default=5, gt=0)

    @model_validator(mode="after")
    def _check_staleness_window(self) -> Self:
        if self.stale_telemetry_seconds <= self.telemetry_interval_seconds:
            raise ValueError("stale_telemetry_seconds must exceed telemetry_interval_seconds")
        return self


class ExecutionConfig(_Section):
    default_timeout_seconds: int = Field(default=3600, gt=0)
    termination_grace_seconds: float = Field(default=10, ge=0)
    max_retries: int = Field(default=3, ge=0)
    retry_backoff_seconds: float = Field(default=10, ge=0)
    retry_backoff_max_seconds: float = Field(default=600, ge=0)
    retry_interrupted: bool = False
    log_directory: ExpandedPath = DEFAULT_LOG_DIRECTORY
    max_log_size_mb: int = Field(default=100, gt=0)
    log_retention_days: float | None = Field(default=None, gt=0, le=36500)
    inherited_environment: tuple[str, ...] = ()

    def retry_delay(self, failed_attempts: int) -> float:
        """Return how many seconds to wait before the next attempt: twice as long each time."""
        delay = self.retry_backoff_seconds * 2.0 ** min(failed_attempts - 1, 64)
        return min(delay, self.retry_backoff_max_seconds)


class SecurityConfig(_Section):
    authentication_enabled: bool = True
    allow_remote_access: bool = False
    api_key_file: ExpandedPath = DEFAULT_API_KEY_FILE
    allowed_working_dirs: tuple[ExpandedPath, ...] = ()


class WorkerConfig(_Section):
    """For ``gpuqueue worker run``. A daemon ignores it."""

    credentials_file: ExpandedPath = DEFAULT_WORKER_CREDENTIALS_FILE
    state_directory: ExpandedPath = DEFAULT_WORKER_STATE_DIRECTORY
    ca_file: ExpandedPath | None = None
    """Certificates to trust instead of the system's, for a daemon behind a private one."""
    allow_plain_http: bool = False
    """Whether to connect without TLS to another machine. Only sensible inside a VPN."""


class NotifierConfig(_Section):
    """Something to be told about events of jobs."""

    type: str = Field(min_length=1)
    """``webhook``, or the name of a plugin."""
    events: tuple[EventType, ...] = Field(
        default=(
            EventType.JOB_COMPLETED,
            EventType.JOB_FAILED,
            EventType.JOB_TIMED_OUT,
            EventType.JOB_INTERRUPTED,
            EventType.JOB_CANCELLED,
        ),
        min_length=1,
    )
    max_age_hours: float = Field(default=24, gt=0)
    """Events that could not be passed on for this long are dropped."""
    options: dict[str, Any] = Field(default_factory=dict)
    """Depend on the type."""


NotifierName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]


class LoggingConfig(_Section):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    format: Literal["json", "console"] = "json"


class Settings(_Section):
    """Complete, validated GPUQueue configuration."""

    # Factories, because defaults containing "~" must be expanded per instance, not at import.
    server: ServerConfig = Field(default_factory=ServerConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    gpu: GPUConfig = Field(default_factory=GPUConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    worker: WorkerConfig = Field(default_factory=WorkerConfig)
    notifications: dict[NotifierName, NotifierConfig] = Field(default_factory=dict)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)

    @property
    def default_worker(self) -> str:
        """What a job that does not name a machine gets."""
        return self.scheduler.default_worker or ("any" if self.gpu.backend == "none" else "local")

    @model_validator(mode="after")
    def _guard_remote_access(self) -> Self:
        if is_loopback_host(self.server.host):
            return self
        if not self.security.allow_remote_access:
            raise ValueError(
                f"server.host '{self.server.host}' is not a loopback address; "
                "set security.allow_remote_access to true to permit this"
            )
        if not self.security.authentication_enabled:
            raise ValueError(
                "security.authentication_enabled must be true when server.host is not loopback"
            )
        return self


def load_settings(
    config_path: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> Settings:
    """Merge every configuration source and validate the result.

    A file named explicitly (by argument or ``GPUQUEUE_CONFIG``) must exist; the default file is
    optional. ``None`` values in ``overrides`` mean "not given".
    """
    env = os.environ if environ is None else environ
    merged = _read_file(config_path, env)
    _merge(merged, _read_environment(env))
    _merge(
        merged,
        {
            section: {key: value for key, value in values.items() if value is not None}
            for section, values in (overrides or {}).items()
        },
    )
    try:
        return Settings.model_validate(merged)
    except ValidationError as exc:
        # Report locations and reasons only; input values could be sensitive.
        problems = [
            f"{'.'.join(str(part) for part in error['loc']) or 'configuration'}: "
            f"{error['msg'].removeprefix('Value error, ')}"
            for error in exc.errors(include_url=False, include_context=False, include_input=False)
        ]
        raise ConfigurationError(
            "Invalid configuration:\n" + "\n".join(f"  - {problem}" for problem in problems),
            details={"problems": problems},
        ) from None


def _read_file(config_path: Path | None, env: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    explicit = config_path or (Path(env[ENV_CONFIG_PATH]) if env.get(ENV_CONFIG_PATH) else None)
    path = (explicit or DEFAULT_CONFIG_PATH).expanduser()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if explicit is None:
            return {}
        raise ConfigurationError(f"Configuration file '{path}' does not exist.") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigurationError(f"Cannot read configuration file '{path}': {exc}") from exc

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise ConfigurationError(f"'{path}' is not valid YAML{where}.") from None

    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigurationError(f"'{path}' must contain a mapping of configuration sections.")
    result: dict[str, dict[str, Any]] = {}
    for section, values in data.items():
        # A section whose entries are all commented out parses as None.
        if values is not None and not isinstance(values, dict):
            raise ConfigurationError(f"Section '{section}' in '{path}' must be a mapping.")
        result[str(section)] = dict(values or {})
    return result


def _read_environment(env: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for name, value in env.items():
        if not name.startswith(ENV_PREFIX) or name == ENV_CONFIG_PATH:
            continue
        section, delimiter, key = (
            name.removeprefix(ENV_PREFIX).lower().partition(ENV_NESTED_DELIMITER)
        )
        if delimiter:
            result.setdefault(section, {})[key] = value
            continue
        # Catch GPUQUEUE_SERVER_HOST, which would otherwise be silently ignored.
        for known in Settings.model_fields:
            if section.startswith(f"{known}_"):
                suggestion = f"{ENV_PREFIX}{known}__{section.removeprefix(f'{known}_')}".upper()
                raise ConfigurationError(
                    f"Environment variable {name} is not recognised; did you mean {suggestion}?"
                )
    return result


def _merge(base: dict[str, dict[str, Any]], extra: Mapping[str, Mapping[str, Any]]) -> None:
    for section, values in extra.items():
        base.setdefault(section, {}).update(values)
