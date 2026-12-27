import errno
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from gpuqueue.domain import JobStatus, LogStream
from gpuqueue.execution import LogJanitor, LogStore
from tests.execution.bench import Bench


def test_old_output_is_dropped_and_offsets_stay_valid(tmp_path: Path) -> None:
    store = LogStore(tmp_path, max_bytes=100)
    writer = store.create("job/1/stdout")
    written = b"".join(b"%09d\n" % number for number in range(100))
    for start in range(0, len(written), 33):
        writer.write(written[start : start + 33])
        on_disk = sum(path.stat().st_size for path in (tmp_path / "job/1").iterdir())
        assert on_disk <= 100
    writer.close()
    assert writer.total_bytes == 1000

    chunk = store.read("job/1/stdout", offset=0, limit=1000)
    assert (chunk.offset, chunk.next_offset, chunk.end_offset) == (900, 1000, 1000)
    assert chunk.text.encode() == written[900:]
    # Across the boundary between two segments.
    assert store.read("job/1/stdout", offset=940, limit=20).text.encode() == written[940:960]
    after = store.read("job/1/stdout", offset=5000, limit=10)
    assert (after.text, after.next_offset) == ("", 1000)


def test_tail(tmp_path: Path) -> None:
    store = LogStore(tmp_path, max_bytes=1000)
    writer = store.create("a/out")
    writer.write(b"one\ntwo\nthree")
    writer.close()
    chunk = store.tail("a/out", lines=2, limit=100)
    assert (chunk.text, chunk.offset, chunk.next_offset) == ("two\nthree", 4, 13)
    assert store.tail("a/out", lines=9, limit=100).text == "one\ntwo\nthree"
    assert store.tail("a/out", lines=9, limit=5).text == "three"
    assert store.tail("a/none", lines=9, limit=5).text == ""


def test_following_never_splits_characters(tmp_path: Path) -> None:
    text = "aé€😀" * 5
    store = LogStore(tmp_path, max_bytes=1000)
    writer = store.create("a/out")
    writer.write(text.encode())
    writer.close()
    for limit in (4, 5, 6, 7):
        offset, parts = 0, []
        while (chunk := store.read("a/out", offset=offset, limit=limit)).text:
            parts.append(chunk.text)
            offset = chunk.next_offset
        assert "".join(parts) == text


def test_binary_output_is_readable_and_makes_progress(tmp_path: Path) -> None:
    store = LogStore(tmp_path, max_bytes=1000)
    writer = store.create("a/out")
    writer.write(b"\xff\x80\x80\x80\x80\x80\xf0")
    writer.close()
    offset = 0
    for _ in range(7):
        offset = store.read("a/out", offset=offset, limit=4).next_offset
    assert offset == 7


def test_files_are_private(tmp_path: Path) -> None:
    store = LogStore(tmp_path / "logs", max_bytes=10)
    store.create("job/1/stdout").close()
    modes = {path.stat().st_mode & 0o077 for path in (tmp_path / "logs").rglob("*")}
    assert modes == {0}


def test_full_disk_is_survived(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    writer = LogStore(tmp_path, max_bytes=10).create("a/out")

    def full(*_args: object) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", full)
        writer.write(b"x")
    writer.write(b"y")
    assert writer.total_bytes == 0


def test_old_logs_are_deleted_and_recent_ones_kept(bench: Bench) -> None:
    old = bench.run("print('old')")
    between = datetime.now(UTC)
    recent = bench.run("print('recent')")
    running = bench.start("print('running', flush=True); ready(); time.sleep(600)")
    bench.wait_ready()

    LogJanitor(bench.database, bench.logs, retention_days=None).clean_once()
    assert bench.output(old) == "old\n"
    LogJanitor(
        bench.database,
        bench.logs,
        retention_days=7,
        clock=lambda: between + timedelta(days=7),
    ).clean_once()
    assert bench.output(old) == ""
    assert bench.output(recent) == "recent\n"
    assert sorted(path.name for path in bench.config.log_directory.iterdir()) == sorted(
        [recent, running]
    )
    assert bench.manager.find_log(old, LogStream.STDOUT) == (1, None)
    assert bench.manager.get(old).job.status is JobStatus.COMPLETED


def test_logs_that_cannot_be_deleted_are_tried_again(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = bench.run("print('x')")
    janitor = LogJanitor(
        bench.database,
        bench.logs,
        retention_days=1,
        clock=lambda: datetime.now(UTC) + timedelta(days=2),
    )
    with monkeypatch.context() as patch:

        def refuse(_self: LogStore, _path: str) -> None:
            raise PermissionError(13, "denied")

        patch.setattr(LogStore, "delete", refuse)
        janitor.clean_once()
    assert bench.output(job_id) == "x\n"
    janitor.clean_once()
    assert bench.output(job_id) == ""
