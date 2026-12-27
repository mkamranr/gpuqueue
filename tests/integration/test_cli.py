"""The command line against a real daemon, with a fake GPU and real processes."""

import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.integration.support import KEY

EXAMPLES = Path(__file__).parents[2] / "examples"

type CLI = Callable[..., subprocess.CompletedProcess[str]]


@pytest.fixture
def environment(endpoint: str) -> dict[str, str]:
    (Path(os.environ["HOME"])).mkdir(exist_ok=True)
    path = f"{Path(sys.executable).parent}:{os.environ['PATH']}"
    return os.environ | {"GPUQUEUE_ENDPOINT": endpoint, "GPUQUEUE_API_KEY": KEY, "PATH": path}


@pytest.fixture
def cli(environment: dict[str, str], tmp_path: Path) -> CLI:
    def run(*arguments: str, code: int = 0) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [sys.executable, "-m", "gpuqueue", *arguments],
            env=environment,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == code, result.stderr
        return result

    return run


def submit(cli: CLI, code: str, *options: str) -> str:
    return cli("submit", "--vram", "1", *options, "--", sys.executable, "-c", code).stdout.strip()


def wait(cli: CLI, job_id: str, code: int = 0) -> str:
    return cli("jobs", "wait", job_id, "--poll-interval", "0.1", code=code).stdout.strip()


def test_life_of_a_job(cli: CLI, tmp_path: Path) -> None:
    code = (
        "import os, pathlib, sys\n"
        "flag = pathlib.Path('flag'); print('in', os.getcwd(), flush=True)\n"
        "if not flag.exists(): flag.touch(); sys.exit(3)"
    )
    job_id = submit(cli, code, "--name", "two tries")
    assert wait(cli, job_id, code=7) == "FAILED"
    assert "Exit code:     3" in cli("jobs", "get", job_id).stdout
    assert cli("jobs", "retry", job_id).stdout == "QUEUED\n"
    assert wait(cli, job_id) == "COMPLETED"
    assert cli("jobs", "retry", job_id, code=6).stdout == ""

    assert cli("jobs", "logs", job_id).stdout == f"in {tmp_path}\n"
    assert cli("jobs", "logs", job_id, "--follow", "--attempt", "1").stdout == f"in {tmp_path}\n"
    assert "job.submitted" in cli("jobs", "events", job_id).stdout
    assert "two tries" in cli("jobs", "list", "--status", "completed").stdout
    page = json.loads(cli("jobs", "list", "--status", "failed", "-o", "json").stdout)
    assert page["items"] == []
    assert json.loads(cli("jobs", "get", job_id, "-o", "json").stdout)["status"] == "COMPLETED"
    assert "1 COMPLETED" in cli("status").stdout


def test_cancelling_and_waiting(cli: CLI) -> None:
    job_id = submit(cli, "import time; time.sleep(600)")
    cli("jobs", "wait", job_id, "--timeout", "0", code=8)
    cli("jobs", "cancel", job_id)
    assert wait(cli, job_id, code=7) == "CANCELLED"


def test_gpus(cli: CLI) -> None:
    def state() -> object:
        return json.loads(cli("gpu", "list", "-o", "json").stdout)["items"][0]["enabled"]

    assert "GPU-a" in cli("gpu", "list").stdout
    assert "disabled" in cli("gpu", "disable", "GPU-a").stdout
    assert state() is False
    cli("gpu", "enable", "GPU-a")
    assert state() is True
    assert "24576 MB" in cli("gpu", "inspect", "GPU-a").stdout
    cli("gpu", "inspect", "GPU-b", code=5)


def test_following_shows_output_as_it_appears_and_across_retries(
    cli: CLI, environment: dict[str, str], tmp_path: Path
) -> None:
    # The job only goes on once its first line has been shown.
    code = (
        "import pathlib, sys, time\n"
        "print('start', flush=True)\n"
        "while not pathlib.Path('seen').exists(): time.sleep(0.05)\n"
        "print('end')\n"
        "retried = pathlib.Path('retried')\n"
        "if not retried.exists(): retried.touch(); sys.exit(1)"
    )
    job_id = submit(cli, code, "--retries", "1")
    with subprocess.Popen(
        [sys.executable, "-m", "gpuqueue", "jobs", "logs", "-f", job_id],
        env=environment,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        watchdog = threading.Timer(60, process.kill)
        watchdog.start()
        try:
            assert process.stdout is not None
            assert process.stdout.readline() == "start\n"
            (tmp_path / "seen").touch()
            assert process.stdout.read() == "end\nstart\nend\n"
        finally:
            watchdog.cancel()
    assert process.returncode == 0


def test_job_file_example(cli: CLI) -> None:
    job_id = cli("submit", str(EXAMPLES / "basic/job.yaml")).stdout.strip()
    assert wait(cli, job_id) == "COMPLETED"
    assert cli("jobs", "logs", job_id).stdout == "Running on GPU-a\n"


@pytest.mark.parametrize(("code", "expected"), [("print('hi')", 0), ("print('hi'); exit(1)", 7)])
def test_script_example(
    environment: dict[str, str], tmp_path: Path, code: str, expected: int
) -> None:
    result = subprocess.run(
        [EXAMPLES / "cli/run.sh", "--vram", "1", "--", sys.executable, "-c", code],
        env=environment,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (result.returncode, result.stdout) == (expected, "hi\n"), result.stderr


def test_interrupting_the_script_example_cancels_the_job(
    cli: CLI, environment: dict[str, str], tmp_path: Path
) -> None:
    code = "import time; print('ready', flush=True); time.sleep(600)"
    with subprocess.Popen(
        [EXAMPLES / "cli/run.sh", "--vram", "1", "--", sys.executable, "-c", code],
        env=environment,
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as process:
        watchdog = threading.Timer(60, os.killpg, (process.pid, signal.SIGKILL))
        watchdog.start()
        try:
            assert process.stdout is not None
            assert process.stdout.readline() == "ready\n"
            os.killpg(process.pid, signal.SIGINT)  # What Ctrl-C does.
            assert process.wait() == 130
        finally:
            watchdog.cancel()
    (job,) = json.loads(cli("jobs", "list", "-o", "json").stdout)["items"]
    assert wait(cli, job["id"], code=7) == "CANCELLED"
