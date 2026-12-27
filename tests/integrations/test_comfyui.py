"""The ComfyUI runner, against a stand-in that speaks ComfyUI's protocol."""

import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from gpuqueue.integrations import comfyui
from gpuqueue.integrations.comfyui import Workflow, load_workflow, run_workflows, set_inputs
from gpuqueue.integrations.gpu import MemoryShare
from gpuqueue.integrations.server import IntegrationError

type Run = Callable[..., list[Path]]


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    home = tmp_path / "ComfyUI"
    (home / "output").mkdir(parents=True)
    shutil.copy(Path(__file__).with_name("fake_comfyui.py"), home / "main.py")
    return home


@pytest.fixture
def reports(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, str | None]]:
    found: list[tuple[float, str | None]] = []
    monkeypatch.setattr(comfyui, "report_progress", lambda *report: found.append(report))
    return found


@pytest.fixture
def run(directory: Path, reports: list[Any]) -> Run:
    def call(*workflows: Workflow, options: list[str] | None = None) -> list[Path]:
        return run_workflows(
            [(f"w{index}", workflow) for index, workflow in enumerate(workflows)],
            directory=directory,
            python=sys.executable,
            output_directory=None,
            options=options or [],
            timeout=20,
            announce=print,
        )

    return call


def node(kind: str = "Save", **inputs: Any) -> dict[str, Any]:
    return {"class_type": kind, "inputs": inputs}


def test_workflows_run_in_order(run: Run, directory: Path, reports: list[Any]) -> None:
    files = run({"1": node(name="a"), "2": node(name="b")}, {"1": node(name="c")})
    assert files == [directory / "output" / f"{name}.png" for name in "abc"]
    assert all(file.exists() for file in files)
    percents = [percent for percent, _ in reports]
    assert percents == sorted(percents)
    assert percents[0] == 12.5  # Half of the first of two nodes, in the first of two workflows.
    assert reports[-1] == (100, "w1")


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("Fail", r"w0 failed in node 1 \(Fail\): out of paint$"),
        ("Crash", "The server ended with exit code 3"),
        ("Unknown", r"rejected w0:\n  Node 1 \(Unknown\): Value not in list: ckpt"),
        ("Partly", r"rejected w0:\n  Node 1 \(Partly\)"),
    ],
)
def test_failures_are_explained(run: Run, kind: str, message: str) -> None:
    with pytest.raises(IntegrationError, match=message):
        run({"1": node(kind, name="a")})


def test_failure_to_start(run: Run) -> None:
    with pytest.raises(IntegrationError, match="exit code 1"):
        run({"1": node(name="a")}, options=["--fail-to-start"])


@pytest.mark.parametrize(
    ("share", "options", "expected"),
    [
        # 20 GB are free, of which 12 are ours: ComfyUI must leave 8 for others.
        (MemoryShare(12288, 24576, 20480), [], "8.00"),
        (MemoryShare(12288, 24576, 10240), [], "0.40"),
        (MemoryShare(12288, 24576, 20480), ["--reserve-vram", "1"], "1"),
        (None, [], None),
    ],
)
def test_others_keep_their_memory(
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    share: MemoryShare | None,
    options: list[str],
    expected: str | None,
) -> None:
    monkeypatch.setattr(comfyui, "read_memory_share", lambda: share)
    run({"1": node(name="a")}, options=options)
    output = capfd.readouterr().out
    line = next(line for line in output.splitlines() if line.startswith("arguments"))
    given = json.loads(line.removeprefix("arguments "))
    values = [given[i + 1] for i, value in enumerate(given) if value == "--reserve-vram"]
    assert values == ([expected] if expected else [])
    assert ("may use all of it" in output) == (share is None)


def test_inputs_can_be_set() -> None:
    workflow: Workflow = {"3:1": node(seed=1, model=["4", 0]), "6": node(text="cat")}
    set_inputs(workflow, ["3:1.seed=42", "6.text=7=seven"])
    assert workflow["3:1"]["inputs"]["seed"] == 42
    assert workflow["6"]["inputs"]["text"] == "7=seven"
    for wrong in ("6.text", "text=x", "9.text=x", "6.size=1", "3:1.model=x", "3:1.seed=many"):
        with pytest.raises(IntegrationError):
            set_inputs(workflow, [wrong])


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ('{"nodes": [], "links": []}', "API format instead"),
        ("{", "not valid JSON"),
        ("{}", "not a ComfyUI workflow"),
        ('{"1": {"inputs": {}}}', "not a ComfyUI workflow"),
    ],
)
def test_unusable_files(tmp_path: Path, content: str, message: str) -> None:
    file = tmp_path / "w.json"
    file.write_text(content)
    with pytest.raises(IntegrationError, match=message):
        load_workflow(file)
