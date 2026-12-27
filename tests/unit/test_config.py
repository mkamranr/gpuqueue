from pathlib import Path

import pytest

from gpuqueue.config import ExecutionConfig, Settings, is_loopback_host, load_settings
from gpuqueue.exceptions import ConfigurationError


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_are_safe_and_expanded() -> None:
    settings = load_settings(environ={})

    assert settings.server.host == "127.0.0.1"
    assert settings.server.port == 8765
    assert settings.security.authentication_enabled is True
    assert settings.security.allow_remote_access is False
    assert settings.gpu.allow_unbounded_jobs is False
    home = Path.home()
    assert settings.database.path == home / ".local/share/gpuqueue/gpuqueue.db"
    assert settings.execution.log_directory == home / ".local/share/gpuqueue/logs"


def test_precedence_file_then_environment_then_overrides(tmp_path: Path) -> None:
    path = write(tmp_path / "c.yaml", "server: {port: 1001}\nscheduler: {interval_ms: 10}\n")
    env = {"GPUQUEUE_SERVER__PORT": "1002"}

    assert load_settings(path, environ={}).server.port == 1001
    assert load_settings(path, environ=env).server.port == 1002
    settings = load_settings(path, environ=env, overrides={"server": {"port": 1003}})
    assert settings.server.port == 1003
    assert settings.scheduler.interval_ms == 10


def test_unset_overrides_are_ignored() -> None:
    settings = load_settings(environ={}, overrides={"server": {"host": None, "port": None}})
    assert settings == Settings()


def test_default_file_is_read_and_environment_can_name_another(tmp_path: Path) -> None:
    default = Path.home() / ".config/gpuqueue/config.yaml"
    default.parent.mkdir(parents=True)
    write(default, "server: {port: 2001}")
    other = write(tmp_path / "other.yaml", "server: {port: 2002}")

    assert load_settings(environ={}).server.port == 2001
    assert load_settings(environ={"GPUQUEUE_CONFIG": str(other)}).server.port == 2002


@pytest.mark.parametrize("text", ["", "server:\n"])
def test_empty_file_and_section_mean_defaults(tmp_path: Path, text: str) -> None:
    assert load_settings(write(tmp_path / "c.yaml", text), environ={}) == Settings()


def test_explicit_missing_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="does not exist"):
        load_settings(tmp_path / "absent.yaml", environ={})


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("server: [", "not valid YAML"),
        ("- a", "must contain a mapping"),
        ("server: 5", "must be a mapping"),
        ("server: {prot: 1}", "server.prot"),
        ("servers: {port: 1}", "servers"),
        ("server: {port: 70000}", "server.port"),
        ("scheduler: {interval_ms: 0}", "scheduler.interval_ms"),
        ("gpu: {safety_margin_gb: .nan}", "gpu.safety_margin_gb"),
        ("gpu: {stale_telemetry_seconds: 1}", "must exceed telemetry_interval_seconds"),
        ("execution: {log_directory: logs}", "absolute path"),
        ("database: {url: 'postgresql://u:hunter2@h/db'}", "only sqlite"),
        ("database: {url: 'sqlite:///relative.db'}", "absolute file path"),
        ("database: {url: 'sqlite://'}", "absolute file path"),
        ("database: {url: nonsense}", "not a valid database URL"),
    ],
)
def test_invalid_files_produce_actionable_errors(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message) as caught:
        load_settings(write(tmp_path / "c.yaml", text), environ={})
    assert "hunter2" not in str(caught.value)


def test_misspelt_environment_variable_is_rejected_with_a_hint() -> None:
    with pytest.raises(ConfigurationError, match="GPUQUEUE_SERVER__HOST"):
        load_settings(environ={"GPUQUEUE_SERVER_HOST": "0.0.0.0"})  # noqa: S104


def test_remote_binding_requires_opt_in_and_authentication() -> None:
    remote = {"GPUQUEUE_SERVER__HOST": "0.0.0.0"}  # noqa: S104
    allowed = remote | {"GPUQUEUE_SECURITY__ALLOW_REMOTE_ACCESS": "true"}

    with pytest.raises(ConfigurationError, match="allow_remote_access"):
        load_settings(environ=remote)
    with pytest.raises(ConfigurationError, match="authentication_enabled"):
        load_settings(environ=allowed | {"GPUQUEUE_SECURITY__AUTHENTICATION_ENABLED": "false"})
    assert load_settings(environ=allowed).server.host == "0.0.0.0"  # noqa: S104


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("127.9.9.9", True),
        ("::1", True),
        ("localhost", True),
        ("0.0.0.0", False),  # noqa: S104
        ("::", False),
        ("192.168.1.5", False),
        ("localhost.example.com", False),
    ],
)
def test_is_loopback_host(host: str, expected: bool) -> None:
    assert is_loopback_host(host) is expected


def test_database_credentials_are_refused_without_repeating_them() -> None:
    env = {"GPUQUEUE_DATABASE__URL": "sqlite://user:secret@host//tmp/x.db"}
    with pytest.raises(ConfigurationError, match="credentials") as caught:
        load_settings(environ=env)
    assert "secret" not in str(caught.value)


def test_retry_delay_doubles_up_to_a_limit() -> None:
    config = ExecutionConfig(retry_backoff_seconds=10, retry_backoff_max_seconds=35)
    assert [config.retry_delay(n) for n in (1, 2, 3, 10**6)] == [10, 20, 35, 35]
    assert ExecutionConfig(retry_backoff_seconds=0).retry_delay(3) == 0
