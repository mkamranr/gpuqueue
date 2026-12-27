"""The Prometheus text format."""

import math
from collections.abc import Iterable, Mapping
from typing import Final, Literal

from gpuqueue.metrics import DurationSummary

CONTENT_TYPE: Final = "text/plain; version=0.0.4; charset=utf-8"

Labels = Mapping[str, str]


class Exposition:
    """Collects metrics. Names and labels are part of the compatibility promise."""

    def __init__(self) -> None:
        self._lines: list[str] = []

    def add(
        self,
        name: str,
        kind: Literal["gauge", "counter"],
        help_text: str,
        samples: Iterable[tuple[Labels, float | None]],
    ) -> None:
        """Add a metric. Unknown values are left out, because they must not look like zero."""
        known = [(labels, value) for labels, value in samples if value is not None]
        if known:
            self._describe(name, kind, help_text)
            self._lines += [_sample(name, labels, value) for labels, value in known]

    def add_durations(
        self, name: str, help_text: str, samples: Iterable[tuple[Labels, DurationSummary]]
    ) -> None:
        """Add a histogram."""
        self._describe(name, "histogram", help_text)
        for labels, summary in samples:
            total = 0
            for bound, count in zip((*summary.bounds, math.inf), summary.counts, strict=True):
                total += count
                self._lines.append(
                    _sample(f"{name}_bucket", {**labels, "le": _number(bound)}, total)
                )
            self._lines.append(_sample(f"{name}_sum", labels, summary.total_seconds))
            self._lines.append(_sample(f"{name}_count", labels, summary.count))

    def render(self) -> str:
        return "\n".join(self._lines) + "\n"

    def _describe(self, name: str, kind: str, help_text: str) -> None:
        self._lines += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}"]


def _sample(name: str, labels: Labels, value: float) -> str:
    text = ",".join(f'{label}="{_escape(content)}"' for label, content in labels.items())
    return f"{name}{{{text}}} {_number(value)}" if text else f"{name} {_number(value)}"


def _escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("\n", r"\n").replace('"', r"\"")


def _number(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    return str(int(value)) if float(value).is_integer() else repr(float(value))
