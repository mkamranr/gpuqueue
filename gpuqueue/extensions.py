"""Finding and loading plugins: Python packages that extend GPUQueue.

A plugin announces itself with an entry point. Being installed is not enough for it to run: its
code is only imported if the configuration names it. docs/plugins.md describes how to write one.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import Any, Final

from gpuqueue.exceptions import ConfigurationError

HARDWARE_GROUP: Final = "gpuqueue.hardware"
NOTIFIER_GROUP: Final = "gpuqueue.notifiers"

Factory = Callable[[Mapping[str, Any]], Any]


@dataclass(frozen=True, slots=True)
class InstalledPlugin:
    group: str
    name: str
    package: str | None
    version: str | None


def installed_plugins() -> list[InstalledPlugin]:
    """List plugins without importing them."""
    return [
        InstalledPlugin(
            group,
            entry.name,
            entry.dist.name if entry.dist else None,
            entry.dist.version if entry.dist else None,
        )
        for group in (HARDWARE_GROUP, NOTIFIER_GROUP)
        for entry in sorted(entry_points(group=group), key=lambda entry: entry.name)
    ]


def create_from_plugin(
    group: str, name: str, options: Mapping[str, Any], *, builtin: Mapping[str, Factory], where: str
) -> Any:
    """Create what ``name`` stands for. A plugin cannot replace something built in.

    ``where`` is the setting that contains the name, for messages.
    """
    factory = builtin.get(name) or _load(group, name, builtin, where)
    try:
        return factory(options)
    except ConfigurationError:
        raise
    except Exception as exc:
        # Options can contain credentials, but whoever raises this chooses the words.
        raise ConfigurationError(
            f"{where}: '{name}' does not accept its options: {exc or type(exc).__name__}"
        ) from exc


def _load(group: str, name: str, builtin: Mapping[str, Factory], where: str) -> Factory:
    found: list[EntryPoint] = list(entry_points(group=group, name=name))
    if not found:
        others = {entry.name for entry in entry_points(group=group)}
        known = ", ".join(sorted({*builtin, *others}))
        raise ConfigurationError(
            f"{where}: there is no '{name}'. Available: {known}. A plugin must be installed in "
            "the same environment as GPUQueue."
        )
    if len(found) > 1:
        packages = ", ".join(sorted(entry.dist.name if entry.dist else "?" for entry in found))
        raise ConfigurationError(
            f"{where}: several installed packages provide '{name}': {packages}."
        )
    try:
        factory = found[0].load()
    except Exception as exc:
        raise ConfigurationError(f"{where}: the plugin '{name}' cannot be loaded: {exc}") from exc
    if not callable(factory):
        raise ConfigurationError(f"{where}: the plugin '{name}' is not callable.")
    return factory  # type: ignore[no-any-return]  # Whatever it returns is used as documented.
