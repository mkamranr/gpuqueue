"""Structured logging.

GPUQueue and third-party (uvicorn, alembic) records share one pipeline, so every line has the same
shape: ``timestamp``, ``level``, ``component``, ``event`` plus context such as ``job_id``.
"""

import logging
import sys
from collections.abc import Mapping
from typing import Any, Final, TextIO, cast

import structlog
from structlog.typing import EventDict, Processor, WrappedLogger

from gpuqueue.config import LoggingConfig
from gpuqueue.constants import API_PREFIX

REDACTED: Final = "[REDACTED]"

_SENSITIVE_FRAGMENTS: Final = (
    "secret",
    "token",
    "password",
    "api_key",
    "apikey",
    "authorization",
    "credential",
)
# Command arguments and environments routinely carry credentials, so neither is ever logged.
_SENSITIVE_KEYS: Final = frozenset({"environment", "env", "command", "argv"})


def get_logger(component: str) -> structlog.stdlib.BoundLogger:
    """Return a logger that tags every record with ``component``.

    Records always travel through the standard library, so GPUQueue code used as a library stays
    quiet until the application configures logging, and never writes to stdout.
    """
    return cast(
        structlog.stdlib.BoundLogger,
        structlog.wrap_logger(
            logging.getLogger(f"gpuqueue.{component}"),
            processors=[
                structlog.stdlib.filter_by_level,
                *_shared_processors(),
                structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
            ],
            wrapper_class=structlog.stdlib.BoundLogger,
            component=component,
        ),
    )


def _is_worth_logging(record: logging.LogRecord) -> bool:
    """Drop what every worker sends every second or two, unless it was refused."""
    match record.args:
        case (_, _, str(path), _, int(status)):
            return status >= 400 or not path.startswith(f"{API_PREFIX}/worker/")
    return True


def configure_logging(config: LoggingConfig, *, stream: TextIO | None = None) -> None:
    """Install the process-wide handler and format. Safe to call repeatedly."""
    renderer: Processor = (
        structlog.processors.JSONRenderer(default=str)
        if config.format == "json"
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=_shared_processors(),
            processors=[
                _default_component,
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                renderer,
            ],
        )
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(config.level)
    # Alembic logs routine details at INFO whenever the schema revision is read, which every health
    # check does. GPUQueue reports migrations itself. httpx logs every request that a worker makes.
    for name in ("alembic", "httpx"):
        logging.getLogger(name).setLevel(
            logging.NOTSET if config.level == "DEBUG" else logging.WARNING
        )
    logging.getLogger("uvicorn.access").addFilter(_is_worth_logging)


def _shared_processors() -> list[Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.format_exc_info,
        _redact,
    ]


def _default_component(_: WrappedLogger, __: str, event: EventDict) -> EventDict:
    record = cast(logging.LogRecord, event["_record"])
    event.setdefault("component", record.name)
    return event


def _redact(_: WrappedLogger, __: str, event: EventDict) -> EventDict:
    return cast(EventDict, _redact_mapping(event))


def _redact_mapping(values: Mapping[Any, Any]) -> dict[Any, Any]:
    return {
        key: REDACTED if _is_sensitive(str(key)) else _redact_value(value)
        for key, value in values.items()
    }


def _redact_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _redact_mapping(value)
    if isinstance(value, list | tuple):
        return [_redact_value(item) for item in value]
    return value


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return lowered in _SENSITIVE_KEYS or any(part in lowered for part in _SENSITIVE_FRAGMENTS)
