import math
from typing import Any

import pytest
from pydantic import ValidationError

from gpuqueue.domain import JobPriority, JobSpec, ResourceRequest
from gpuqueue.domain.jobs import validate_log_path


def test_minimal_spec_uses_documented_defaults() -> None:
    spec = JobSpec(command=("python", "a.py"))

    assert spec.priority is JobPriority.NORMAL
    assert spec.resources.gpu == "auto"
    assert spec.resources.exclusive is False
    assert spec.execution.retries == 0


def test_unknown_vram_is_never_zero() -> None:
    assert ResourceRequest().vram_mb is None


@pytest.mark.parametrize(("gb", "mb"), [(12, 12288), (0.5, 512), (0.0001, 1), (1.0001, 1025)])
def test_vram_rounds_up(gb: float, mb: int) -> None:
    assert ResourceRequest(vram_gb=gb).vram_mb == mb


@pytest.mark.parametrize("gpu", ["auto", 0, "GPU-1a2b-3c", [0, 1], ["GPU-a", 2]])
def test_valid_gpu_selectors_round_trip_as_json(gpu: Any) -> None:
    request = ResourceRequest.model_validate({"gpu": gpu})
    assert request.model_dump(mode="json")["gpu"] == gpu
    assert ResourceRequest.model_validate(request.model_dump(mode="json")) == request


@pytest.mark.parametrize(
    "gpu", [-1, True, "any", "GPU-", "GPU-a\n", "0", [], [0, 0], ["auto"], None]
)
def test_invalid_gpu_selectors(gpu: Any) -> None:
    with pytest.raises(ValidationError):
        ResourceRequest.model_validate({"gpu": gpu})


@pytest.mark.parametrize("vram", [0, -1, math.inf, math.nan])
def test_invalid_vram(vram: float) -> None:
    with pytest.raises(ValidationError):
        ResourceRequest(vram_gb=vram)


@pytest.mark.parametrize("label", ["low", "normal", "high", "critical"])
def test_priority_accepts_names(label: str) -> None:
    spec = JobSpec.model_validate({"command": ["x"], "priority": label})
    assert spec.priority.label == label


def test_priorities_are_ordered() -> None:
    assert JobPriority.LOW < JobPriority.NORMAL < JobPriority.HIGH < JobPriority.CRITICAL


@pytest.mark.parametrize(
    "change",
    [
        {"command": []},
        {"command": "python a.py"},
        {"command": [" "]},
        {"command": ["python", "a\0b"]},
        {"priority": "urgent"},
        {"priority": 3},
        {"name": ""},
        {"name": "x" * 201},
        {"working_dir": "relative"},
        {"environment": {"A=B": "1"}},
        {"environment": {"A": "x\0"}},
        {"metadata": {"k": math.nan}},
        {"metadata": {"k": object()}},
        {"metadata": {"k": "x" * 20_000}},
        {"metadata": {"k": "\ud800"}},
        {"command": ["python", "x" * 200_000]},
        {"environment": {"A": "x" * 70_000}},
        {"execution": {"retries": -1}},
        {"execution": {"timeout_seconds": 0}},
        {"shell": True},
    ],
)
def test_invalid_specs(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        JobSpec.model_validate({"command": ["python"]} | change)


@pytest.mark.parametrize("path", ["", ".", "/etc/passwd", "../x", "a/../../x", "a\0b"])
def test_unsafe_log_paths(path: str) -> None:
    with pytest.raises(ValueError, match="log paths"):
        validate_log_path(path)


def test_safe_log_path() -> None:
    assert validate_log_path("job/1/stdout.log") == "job/1/stdout.log"


def test_rejected_input_is_not_quoted_in_errors() -> None:
    with pytest.raises(ValidationError) as caught:
        JobSpec.model_validate({"command": ["x"], "environment": {"BAD=NAME": "hunter2"}})
    assert "hunter2" not in str(caught.value)


def test_priority_is_described_by_name() -> None:
    assert JobSpec(command=("x",)).model_dump()["priority"] == "normal"
    assert JobSpec.model_json_schema()["properties"]["priority"] == {
        "type": "string",
        "enum": ["low", "normal", "high", "critical"],
        "default": "normal",
    }
