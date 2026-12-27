"""Keeps the acceptance script working. Without CUDA, so this validates no hardware."""

import sys
from pathlib import Path

import pytest

from scripts import acceptance

SERVE = [sys.executable, str(Path(__file__).with_name("daemon_process.py"))]


@pytest.fixture(autouse=True)
def _importable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parents[2]))


def test_scenario_passes(capsys: pytest.CaptureFixture[str]) -> None:
    code = acceptance.main(["--no-cuda"], serve=SERVE)
    output = capsys.readouterr().out
    assert code == 0, output
    assert "does not validate any hardware" in output


def test_missing_cuda_is_a_failure(capsys: pytest.CaptureFixture[str]) -> None:
    """The script must never report success on hardware that it could not use."""
    if acceptance.main([], serve=SERVE) == 0:
        pytest.fail("passed on a fake GPU")
    assert "FAILED" in capsys.readouterr().out
