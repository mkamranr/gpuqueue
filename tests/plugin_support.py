"""Installing plugins for tests, without a package manager."""

from pathlib import Path


def install_plugin(directory: Path, package: str, code: str, **entry_points: str) -> None:
    """Create an installed package. ``entry_points`` are ``group="name = object"``."""
    module = package.replace("-", "_")
    (directory / f"{module}.py").write_text(code)
    information = directory / f"{module}-1.0.dist-info"
    information.mkdir()
    (information / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {package}\nVersion: 1.0\n")
    (information / "entry_points.txt").write_text(
        "".join(
            f"[gpuqueue.{group}]\n{name} = {module}:{target}\n"
            for group, entry in entry_points.items()
            for name, _, target in [entry.partition("=")]
        )
    )
