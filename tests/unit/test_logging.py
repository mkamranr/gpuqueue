import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from gpuqueue.config import LoggingConfig
from gpuqueue.logging import REDACTED, configure_logging, get_logger


@pytest.fixture
def stream() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    stream = io.StringIO()
    configure_logging(LoggingConfig(), stream=stream)
    yield stream
    root.handlers[:] = handlers
    root.setLevel(level)


def records(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_records_are_json_with_standard_fields(stream: io.StringIO) -> None:
    get_logger("scheduler").info("job.scheduled", job_id="j1", gpu_uuid="GPU-1")

    (record,) = records(stream)
    assert record.pop("timestamp").endswith("Z")
    assert record == {
        "level": "info",
        "component": "scheduler",
        "event": "job.scheduled",
        "job_id": "j1",
        "gpu_uuid": "GPU-1",
    }


def test_third_party_records_share_the_format(stream: io.StringIO) -> None:
    logging.getLogger("uvicorn.error").warning("port %d", 8765)

    (record,) = records(stream)
    assert record["component"] == "uvicorn.error"
    assert record["event"] == "port 8765"
    assert record["level"] == "warning"


def test_sensitive_fields_are_redacted_at_any_depth(stream: io.StringIO) -> None:
    get_logger("api").info(
        "request",
        api_key="s3cret",
        command=["python", "--key=s3cret"],
        nested={"items": [{"Progress_Token": "s3cret", "kept": 1}]},
    )

    assert "s3cret" not in stream.getvalue()
    (record,) = records(stream)
    assert record["api_key"] == REDACTED
    assert record["nested"] == {"items": [{"Progress_Token": REDACTED, "kept": 1}]}


@pytest.mark.parametrize("name", ["alembic.runtime.migration", "httpx"])
def test_routine_records_are_dropped(stream: io.StringIO, name: str) -> None:
    logging.getLogger(name).info("Context impl SQLiteImpl.")
    logging.getLogger(name).warning("kept")
    assert [record["event"] for record in records(stream)] == ["kept"]


def test_requests_of_workers_are_only_logged_if_refused(stream: io.StringIO) -> None:
    log = logging.getLogger("uvicorn.access")
    for path, status in (("worker/sync", 200), ("worker/sync", 401), ("workers", 200)):
        log.info('%s - "%s %s HTTP/%s" %d', "h:1", "POST", f"/api/v1/{path}", "1.1", status)
    events = [record["event"] for record in records(stream)]
    assert [event.split("/api/v1/")[1] for event in events] == [
        'worker/sync HTTP/1.1" 401',
        'workers HTTP/1.1" 200',
    ]


def test_level_filters_and_exceptions_are_rendered(stream: io.StringIO) -> None:
    log = get_logger("daemon")
    log.debug("hidden")
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        log.exception("failed")

    (record,) = records(stream)
    assert record["event"] == "failed"
    assert "RuntimeError: boom" in record["exception"]


def test_unconfigured_logging_never_writes_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    log = get_logger("database")
    log.info("database.migrated")
    log.warning("something")
    assert capsys.readouterr().out == ""
