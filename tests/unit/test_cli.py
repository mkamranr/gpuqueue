import json
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from gpuqueue import __version__
from gpuqueue.cli.main import app

runner = CliRunner()


def test_version() -> None:
    assert runner.invoke(app, ["version"]).stdout == f"gpuqueue {__version__}\n"
    result = runner.invoke(app, ["version", "--output", "json"])
    assert json.loads(result.stdout) == {"version": __version__}


def test_module_entry_point() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "gpuqueue", "version"], capture_output=True, text=True, check=True
    )
    assert result.stdout == f"gpuqueue {__version__}\n"


def test_config_show_reports_effective_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GPUQUEUE_SERVER__PORT", "9000")

    result = runner.invoke(app, ["config", "show", "--output", "json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["server"] == {
        "host": "127.0.0.1",
        "port": 9000,
        "dashboard_enabled": True,
    }
    assert "port: 9000" in runner.invoke(app, ["config", "show"]).stdout


def test_configuration_errors_have_their_own_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GPUQUEUE_SERVER__PORT", "zero")

    result = runner.invoke(app, ["config", "show"])
    assert result.exit_code == 3
    assert "server.port" in result.stderr


def test_usage_errors_exit_with_two() -> None:
    assert runner.invoke(app, ["nonsense"]).exit_code == 2


def test_serve_refuses_remote_binding_without_opt_in() -> None:
    result = runner.invoke(app, ["serve", "--host", "0.0.0.0"])  # noqa: S104
    assert result.exit_code == 3
    assert "allow_remote_access" in result.stderr


@pytest.mark.parametrize("command", [["mcp"], ["comfyui", "w.json", "--comfyui", "/"]])
def test_missing_optional_parts_are_explained(
    monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    result = runner.invoke(app, command)
    assert result.exit_code == 1
    assert f'{sys.executable} -m pip install ".[{command[0]}]"' in result.stderr
    # That name belongs to someone else on PyPI.
    assert "install gpuqueue" not in result.stderr
