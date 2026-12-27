"""Keeps the promise in docs/compatibility.md."""

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest

from scripts.contract import RECORDED, Contract, describe, find_breaks


@pytest.fixture(scope="module")
def current() -> Contract:
    return describe()


@pytest.fixture(scope="module")
def recorded() -> Contract:
    contract: Contract = json.loads(RECORDED.read_text())
    return contract


def test_nothing_that_was_promised_has_changed(recorded: Contract, current: Contract) -> None:
    assert find_breaks(recorded, current) == []


def test_additions_are_recorded(recorded: Contract, current: Contract) -> None:
    """Otherwise they could be broken unnoticed. Run: python scripts/contract.py --update"""
    assert find_breaks(current, recorded) == []


def schema(contract: Contract, name: str) -> Any:
    return contract["api"]["components"]["schemas"][name]


def operation(contract: Contract, method: str, path: str) -> Any:
    return contract["api"]["paths"][f"/api/v1{path}"][method]


def parameter(contract: Contract, method: str, path: str, name: str) -> Any:
    items = operation(contract, method, path)["parameters"]
    return next(item for item in items if item["name"] == name)


Change = Callable[[Contract], object]

BREAKING: dict[str, tuple[Change, str]] = {
    "path": (
        lambda new: new["api"]["paths"].pop("/api/v1/queue"),
        "GET /api/v1/queue is gone",
    ),
    "answer field": (
        lambda new: schema(new, "JobResponse")["properties"].pop("status"),
        "JobResponse|.status is gone",
    ),
    "answer can be null": (
        lambda new: schema(new, "Pagination")["properties"].update(
            total={"anyOf": [{"type": "integer"}, {"type": "null"}]}
        ),
        "pagination.total can now be null",
    ),
    "answer field optional": (
        lambda new: schema(new, "Pagination")["required"].remove("total"),
        "pagination.total can now be missing",
    ),
    "answer status": (
        lambda new: operation(new, "post", "/jobs")["responses"].pop("202"),
        "POST /api/v1/jobs no longer answers with 202",
    ),
    "body field": (
        lambda new: schema(new, "JobSpec")["properties"].pop("group"),
        "POST /api/v1/jobs body.group is gone",
    ),
    "body field needed": (
        lambda new: schema(new, "JobSpec")["required"].append("name"),
        "POST /api/v1/jobs body.name is now needed",
    ),
    "body type": (
        lambda new: schema(new, "ResourceRequest")["properties"].update(vram_gb={"type": "number"}),
        "body.resources.vram_gb no longer accepts null",
    ),
    "body limit": (
        lambda new: schema(new, "ResourceRequest")["properties"]["gpu_count"].update(maximum=2),
        "body.resources.gpu_count is now limited by maximum 2",
    ),
    "query": (
        lambda new: operation(new, "get", "/jobs")["parameters"].remove(
            parameter(new, "get", "/jobs", "group")
        ),
        "GET /api/v1/jobs no longer has the parameter 'group'",
    ),
    "query needed": (
        lambda new: parameter(new, "get", "/jobs", "group").update(required=True),
        "GET /api/v1/jobs now needs the parameter 'group'",
    ),
    "query limit": (
        lambda new: parameter(new, "get", "/jobs", "limit")["schema"].update(maximum=100),
        "GET /api/v1/jobs 'limit' is now limited by maximum 100",
    ),
    "query value": (
        lambda new: schema(new, "JobStatus")["enum"].remove("PAUSED"),
        "no longer accepts PAUSED",
    ),
    "setting": (
        lambda new: new["configuration"]["$defs"]["GPUConfig"]["properties"].pop("options"),
        "configuration.gpu.options is gone",
    ),
    "setting value": (
        lambda new: new["configuration"]["$defs"]["SchedulerConfig"]["properties"]["policy"][
            "enum"
        ].remove("strict"),
        "configuration.scheduler.policy no longer accepts strict",
    ),
    "sdk method": (
        lambda new: new["sdk"]["GPUQueue"]["members"].pop("retry"),
        "sdk: GPUQueue.retry is gone",
    ),
    "sdk argument": (
        lambda new: new["sdk"]["GPUQueue"]["members"]["submit"]["parameters"].pop("vram_gb"),
        "sdk: GPUQueue.submit no longer has 'vram_gb'",
    ),
    "sdk argument needed": (
        lambda new: new["sdk"]["GPUQueue"]["members"]["submit"]["parameters"].update(name=True),
        "sdk: GPUQueue.submit now needs 'name'",
    ),
    "sdk argument order": (
        lambda new: new["sdk"]["GPUQueue"]["members"]["add_key"]["positional"].reverse(),
        "sdk: GPUQueue.add_key takes its arguments in another order",
    ),
    "sdk error": (
        lambda new: new["sdk"]["NotFoundError"]["bases"].remove("APIError"),
        "sdk: NotFoundError is no longer a APIError",
    ),
    "plugins must do more": (
        lambda new: new["plugins"]["HardwareProvider"]["members"].update(reset={}),
        "plugins: HardwareProvider now needs reset",
    ),
    "command": (
        lambda new: new["cli"].pop("gpuqueue jobs wait"),
        "cli: 'gpuqueue jobs wait' is gone",
    ),
    "option": (
        lambda new: new["cli"]["gpuqueue submit"]["parameters"].pop("--vram"),
        "cli: 'gpuqueue submit' no longer has '--vram'",
    ),
    "exit code": (
        lambda new: new["exit_codes"].update(NOT_FOUND=9),
        "exit code 5 (NOT_FOUND) has changed",
    ),
    "error code": (
        lambda new: new["error_codes"].remove("INVALID_JOB"),
        "error code INVALID_JOB is gone",
    ),
}


@pytest.mark.parametrize("case", BREAKING)
def test_breaking_changes_are_found(current: Contract, case: str) -> None:
    change, expected = BREAKING[case]
    changed = copy.deepcopy(current)
    change(changed)
    message = expected.rpartition("|")[2]
    assert any(message in item for item in find_breaks(current, changed))


COMPATIBLE: dict[str, Change] = {
    "path": lambda new: new["api"]["paths"].update({"/api/v1/new": {"get": {"responses": {}}}}),
    "answer field": lambda new: schema(new, "JobResponse")["properties"].update(
        extra={"type": "string"}
    ),
    "answer value": lambda new: schema(new, "EventType")["enum"].append("job.new"),
    "optional body field": lambda new: schema(new, "JobSpec")["properties"].update(
        extra={"type": "string"}
    ),
    "more accepted": lambda new: parameter(new, "get", "/jobs", "limit")["schema"].update(
        maximum=9999
    ),
    "setting": lambda new: new["configuration"]["$defs"]["GPUConfig"]["properties"].update(
        extra={"type": "string"}
    ),
    "option": lambda new: new["cli"]["gpuqueue submit"]["parameters"].update({"--new": False}),
}


@pytest.mark.parametrize("case", COMPATIBLE)
def test_additions_are_compatible(current: Contract, case: str) -> None:
    changed = copy.deepcopy(current)
    COMPATIBLE[case](changed)
    assert find_breaks(current, changed) == []
    # But they have to be recorded.
    assert find_breaks(changed, current) != []
