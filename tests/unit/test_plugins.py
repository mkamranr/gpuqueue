from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from gpuqueue.cli.main import app
from gpuqueue.config import GPUConfig, NotifierConfig
from gpuqueue.exceptions import ConfigurationError
from gpuqueue.extensions import InstalledPlugin, installed_plugins
from gpuqueue.hardware import create_provider
from gpuqueue.hardware.none import NoHardwareProvider
from gpuqueue.notifications import create_notifier
from tests.plugin_support import install_plugin

BACKEND = """
from gpuqueue.plugins import DiscoveredGPU, DiscoveryResult, GPUMetrics

class Backend:
    def __init__(self, options):
        self.count = options["count"]
    def discover(self):
        return DiscoveryResult(
            tuple(DiscoveredGPU(f"GPU-T{i}", i, "Test", 1000) for i in range(self.count)), "7"
        )
    def get_metrics(self, device_uuid):
        return GPUMetrics(used_memory_mb=100, free_memory_mb=900)
    def job_environment(self, gpu_uuids):
        return {"TEST_VISIBLE_DEVICES": ",".join(gpu_uuids)}
    def close(self):
        pass
"""


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "site"
    directory.mkdir()
    monkeypatch.syspath_prepend(str(directory))
    return directory


def run(*arguments: str) -> Any:
    result = CliRunner().invoke(app, arguments)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result


def test_backend(site: Path, tmp_path: Path) -> None:
    install_plugin(site, "test-backend", BACKEND, hardware="testgpu=Backend")
    provider = create_provider(GPUConfig(backend="testgpu", options={"count": 2}))
    assert [device.uuid for device in provider.discover().devices] == ["GPU-T0", "GPU-T1"]
    assert InstalledPlugin("gpuqueue.hardware", "testgpu", "test-backend", "1.0") in (
        installed_plugins()
    )
    rows = [line.split() for line in run("plugin", "list").stdout.splitlines()]
    assert ["gpu.backend", "testgpu", "test-backend", "1.0"] in rows

    config = tmp_path / "config.yaml"
    config.write_text("gpu: {backend: testgpu, options: {count: 1}}")
    result = run("plugin", "test-gpu", "--config", str(config))
    assert result.exit_code == 0
    assert "TEST_VISIBLE_DEVICES=GPU-T0" in result.stdout


def test_installed_plugins_do_not_run_by_themselves(site: Path) -> None:
    install_plugin(site, "loud", "raise SystemExit('imported')", hardware="loud=Backend")
    assert "loud" in [plugin.name for plugin in installed_plugins()]
    assert run("plugin", "list").exit_code == 0
    assert isinstance(create_provider(GPUConfig(backend="none")), NoHardwareProvider)


def test_a_plugin_cannot_replace_a_builtin(site: Path) -> None:
    install_plugin(site, "impostor", BACKEND, hardware="none=Backend")
    assert isinstance(create_provider(GPUConfig(backend="none")), NoHardwareProvider)


@pytest.mark.parametrize(
    ("code", "entry", "options", "message"),
    [
        ("import missing_module", "x=Backend", {}, "cannot be loaded: No module named"),
        ("", "x=Backend", {}, "cannot be loaded"),
        ("Backend = 3", "x=Backend", {}, "is not callable"),
        (BACKEND, "x=Backend", {}, "does not accept its options: 'count'"),
        (BACKEND, "y=Backend", {}, "there is no 'x'. Available: none, nvidia, y."),
    ],
)
def test_broken_plugins_stop_the_daemon_from_starting(
    site: Path, code: str, entry: str, options: dict[str, Any], message: str
) -> None:
    # Another name each time, because Python remembers imported modules.
    package = f"broken-{abs(hash((code, entry)))}"
    install_plugin(site, package, code, hardware=entry)
    with pytest.raises(ConfigurationError) as failure:
        create_provider(GPUConfig(backend="x", options=options))
    assert failure.value.message.startswith("gpu.backend: ")
    assert message in failure.value.message


def test_two_plugins_of_the_same_name(site: Path) -> None:
    install_plugin(site, "one-b", BACKEND, hardware="same=Backend")
    install_plugin(site, "one-a", BACKEND, hardware="same=Backend")
    with pytest.raises(ConfigurationError, match=r"provide 'same': one-a, one-b\."):
        create_provider(GPUConfig(backend="same"))


def test_builtin_backends_have_no_options() -> None:
    with pytest.raises(ConfigurationError, match="'none' does not accept its options"):
        create_provider(GPUConfig(backend="none", options={"a": 1}))


def test_unknown_notifier() -> None:
    with pytest.raises(ConfigurationError) as failure:
        create_notifier("team", NotifierConfig(type="pigeon"))
    assert failure.value.message.startswith("notifications.team.type: there is no 'pigeon'")


def test_trying_out_a_notifier(site: Path, tmp_path: Path) -> None:
    code = Path("examples/plugin/gpuqueue_jsonlines.py").read_text()
    install_plugin(site, "gpuqueue-jsonlines", code, notifiers="jsonlines=JsonLinesNotifier")
    target, config = tmp_path / "events.jsonl", tmp_path / "config.yaml"
    config.write_text(
        f"notifications: {{log: {{type: jsonlines, options: {{path: {target}}}}},"
        " bad: {type: jsonlines}}"
    )
    result = run("plugin", "test-notifier", "log", "--config", str(config))
    assert (result.exit_code, result.stdout) == (0, "Sent.\n")
    assert "This is only a test" in target.read_text()

    result = run("plugin", "test-notifier", "bad", "--config", str(config))
    assert result.exit_code == 3
    assert "takes exactly one option" in result.stderr
    result = run("plugin", "test-notifier", "other", "--config", str(config))
    assert result.exit_code == 3
    assert "no notifier 'other'" in result.stderr
