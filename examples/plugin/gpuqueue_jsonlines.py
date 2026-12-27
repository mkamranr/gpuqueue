"""An example of a plugin: a notifier that appends each event to a file, one JSON object a line."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from gpuqueue.plugins import Notification


class JsonLinesNotifier:
    def __init__(self, options: Mapping[str, Any]) -> None:
        # Whatever is raised here is shown when the daemon refuses to start.
        unknown = options.keys() - {"path"}
        if unknown or "path" not in options:
            raise ValueError("it takes exactly one option, 'path'")
        self._file = Path(options["path"]).expanduser().open("a", encoding="utf-8")

    def notify(self, notification: Notification) -> None:
        line = {
            "id": notification.id,
            "event": notification.event,
            "at": notification.created_at.isoformat(),
            "job": notification.job_id,
            "summary": notification.summary,
        }
        # If this raises, for example because the disk is full, GPUQueue tries again later.
        self._file.write(json.dumps(line) + "\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()
