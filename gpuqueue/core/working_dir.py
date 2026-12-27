"""Where jobs may start."""

import os
from collections.abc import Sequence
from pathlib import Path


def resolve_working_dir(requested: str | None, allowed: Sequence[Path]) -> str:
    """Return the directory to start in. Raises ``ValueError`` if policy does not permit it.

    Symbolic links are resolved before the comparison, and the result no longer contains any, so a
    link that is changed afterwards cannot lead elsewhere. An empty ``allowed`` permits everything.
    """
    path = Path.home() if requested is None else Path(requested)
    if not allowed:
        return str(path)
    # Not Path.resolve, whose treatment of circular links depends on the version of Python.
    resolved = Path(os.path.realpath(path))
    if not any(resolved.is_relative_to(os.path.realpath(root)) for root in allowed):
        raise ValueError(
            "is required, because the default is not in a directory that this server permits"
            if requested is None
            else "is not in a directory that this server permits"
        )
    return str(resolved)
