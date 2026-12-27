"""Bounded log files.

A stream is stored as segments named by the offset of their first byte in the whole stream, for
example ``stdout.0.log`` and ``stdout.52428800.log``. Only the newest two are kept, so the end of
the output, where errors usually are, always survives, and offsets stay valid when old output is
dropped.
"""

import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from gpuqueue.logging import get_logger

_SEGMENTS_KEPT: Final = 2

_log = get_logger("execution")


@dataclass(frozen=True, slots=True)
class LogChunk:
    text: str
    offset: int
    """Where ``text`` starts. Later than requested if that output has been dropped."""
    next_offset: int
    """Pass this as ``offset`` to continue reading."""
    end_offset: int
    """How much output there has been so far."""


class LogWriter:
    """Appends one stream to disk. Never raises: a full disk must not disturb the workload."""

    def __init__(self, prefix: Path, *, max_bytes: int) -> None:
        self._prefix = prefix
        self._segment_bytes = max(max_bytes // _SEGMENTS_KEPT, 1)
        self._descriptor: int | None = None
        self._segment_used = 0
        self._segments: list[Path] = []
        self._failed = False
        self.total_bytes = 0
        """Bytes written, including any since dropped."""
        self._guard(self._open_segment)

    def write(self, data: bytes) -> None:
        if not self._failed:
            self._guard(lambda: self._write(data))

    def close(self) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None

    def _write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            if self._segment_used >= self._segment_bytes:
                self._open_segment()
            assert self._descriptor is not None  # noqa: S101 - _open_segment sets it or raises
            written = os.write(self._descriptor, view[: self._segment_bytes - self._segment_used])
            self._segment_used += written
            self.total_bytes += written
            view = view[written:]

    def _open_segment(self) -> None:
        self.close()
        path = Path(f"{self._prefix}.{self.total_bytes}.log")
        self._descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self._segment_used = 0
        self._segments.append(path)
        while len(self._segments) > _SEGMENTS_KEPT:
            self._segments.pop(0).unlink(missing_ok=True)

    def _guard(self, operation: Callable[[], None]) -> None:
        try:
            operation()
        except OSError as exc:
            self._failed = True
            self.close()
            _log.error("log.write_failed", path=str(self._prefix), error=exc.strerror)


class LogStore:
    """Creates and reads the logs under one directory."""

    def __init__(self, directory: Path, *, max_bytes: int) -> None:
        self._directory = directory
        self._max_bytes = max_bytes
        self._appending = threading.Lock()

    def create(self, relative_path: str) -> LogWriter:
        """Raises ``OSError`` if the directory cannot be created."""
        prefix = self._directory / relative_path
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent = self._directory
        for part in Path(relative_path).parent.parts:
            parent /= part
            parent.mkdir(mode=0o700, exist_ok=True)
        return LogWriter(prefix, max_bytes=self._max_bytes)

    def read(self, relative_path: str, *, offset: int, limit: int) -> LogChunk:
        """Return up to ``limit`` bytes of output from ``offset``."""
        start, data, end = self.read_bytes(relative_path, offset=offset, limit=limit)
        data = _without_partial_character(data)
        return LogChunk(data.decode(errors="replace"), start, start + len(data), end)

    def read_bytes(self, relative_path: str, *, offset: int, limit: int) -> tuple[int, bytes, int]:
        """Return where the output starts, the output itself, and how much there is overall."""
        prefix = self._directory / relative_path
        # A segment can be dropped between being listed and opened; the list is then out of date.
        for _ in range(5):
            try:
                return _read(prefix, offset=offset, limit=limit)
            except FileNotFoundError:
                continue
        return offset, b"", offset

    def append(self, relative_path: str, *, offset: int, data: bytes) -> int:
        """Add output that was captured elsewhere, and return how much there is afterwards.

        Output that is here already is not added again, so repeating a call is harmless. If some
        is missing before ``offset``, it was dropped where it was captured, and what is here is
        dropped as well, because only the end of the output is kept. Raises ``OSError``.
        """
        prefix = self._directory / relative_path
        with self._appending:
            segments = _segments(prefix)
            end = segments[-1][0] + segments[-1][1].stat().st_size if segments else 0
            if offset > end:
                for _, path in segments:
                    path.unlink()
                segments, end = [], offset
            data = data[end - offset :]
            segment_bytes = max(self._max_bytes // _SEGMENTS_KEPT, 1)
            prefix.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            while data:
                if not segments or end - segments[-1][0] >= segment_bytes:
                    segments.append((end, Path(f"{prefix}.{end}.log")))
                start, path = segments[-1]
                part = data[: segment_bytes - (end - start)]
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(descriptor, "wb") as file:
                    file.write(part)
                end += len(part)
                data = data[len(part) :]
                while len(segments) > _SEGMENTS_KEPT:
                    segments.pop(0)[1].unlink(missing_ok=True)
            return end

    def delete(self, relative_path: str) -> None:
        """Delete a log, and the directories that held it once they are empty."""
        prefix = self._directory / relative_path
        for _, path in _segments(prefix):
            path.unlink(missing_ok=True)
        for directory in prefix.relative_to(self._directory).parents:
            if directory == Path():
                break
            try:
                (self._directory / directory).rmdir()
            except OSError:
                break  # Not empty, or gone already.

    def tail(self, relative_path: str, *, lines: int, limit: int) -> LogChunk:
        """Return the last ``lines`` lines, or as many as fit in ``limit`` bytes."""
        end = self.read(relative_path, offset=0, limit=0).end_offset
        chunk = self.read(relative_path, offset=max(end - limit, 0), limit=limit)
        kept = "".join(chunk.text.splitlines(keepends=True)[-lines:])
        skipped = len(chunk.text.removesuffix(kept).encode()) if kept else 0
        return LogChunk(kept, chunk.offset + skipped, chunk.next_offset, chunk.end_offset)


def _segments(prefix: Path) -> list[tuple[int, Path]]:
    """Return the offset and path of each segment, in order."""
    pattern = re.compile(re.escape(prefix.name) + r"\.(\d+)\.log")
    try:
        names = os.listdir(prefix.parent)
    except FileNotFoundError:
        names = []
    return sorted(
        (int(match[1]), prefix.parent / match[0])
        for match in map(pattern.fullmatch, names)
        if match
    )


def _read(prefix: Path, *, offset: int, limit: int) -> tuple[int, bytes, int]:
    segments = _segments(prefix)
    if not segments:
        return 0, b"", 0
    last_start, last_path = segments[-1]
    end = last_start + last_path.stat().st_size
    start = min(max(offset, segments[0][0]), end)

    data = b""
    for index, (segment_start, path) in enumerate(segments):
        segment_end = segments[index + 1][0] if index + 1 < len(segments) else end
        position = start + len(data)
        wanted = min(limit - len(data), segment_end - position)
        if wanted > 0 and segment_start <= position:
            with path.open("rb") as file:
                file.seek(position - segment_start)
                data += file.read(wanted)
    return start, data, end


def _without_partial_character(data: bytes) -> bytes:
    """Leave a UTF-8 character cut off at the end for the next read, if anything precedes it."""
    for length in range(1, min(4, len(data))):
        byte = data[-length]
        if byte & 0b1100_0000 == 0b1000_0000:
            continue  # A continuation byte: keep looking for the start.
        needed = 4 if byte >= 0b1111_0000 else 3 if byte >= 0b1110_0000 else 2
        return data[:-length] if byte >= 0b1100_0000 and needed > length else data
    return data
