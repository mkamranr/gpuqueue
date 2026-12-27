"""The examples for integrations, as far as they can run without their models."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from gpuqueue.sdk import GPUQueue
from tests.integration.conftest import endpoint, gpu_uuids  # noqa: F401 - a fixture
from tests.integration.support import KEY

EXAMPLES = Path(__file__).parents[2] / "examples"

SERVER = """
import http.server, json, sys
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_GET(self): self.send_response(200); self.end_headers()
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = body["model"] + " heard " + body["messages"][0]["content"]
        self.send_response(200); self.end_headers()
        self.wfile.write(json.dumps({"choices": [{"message": {"content": text}}]}).encode())
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""


def run(endpoint: str, script: str, *arguments: object) -> subprocess.CompletedProcess[str]:  # noqa: F811
    return subprocess.run(
        [sys.executable, EXAMPLES / script, *map(str, arguments)],
        env=os.environ | {"GPUQUEUE_ENDPOINT": endpoint, "GPUQUEUE_API_KEY": KEY},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_comfyui(endpoint: str, tmp_path: Path) -> None:  # noqa: F811
    """The stand-in rejects nodes it does not know, which proves that the workflow arrived."""
    (tmp_path / "home").mkdir()
    comfyui = tmp_path / "ComfyUI"
    (comfyui / ".venv" / "bin").mkdir(parents=True)
    (comfyui / ".venv" / "bin" / "python").symlink_to(sys.executable)
    script = (Path(__file__).with_name("fake_comfyui.py")).read_text()
    (comfyui / "main.py").write_text(script.replace('"Unknown"', '"CheckpointLoaderSimple"'))
    # A link to an environment's interpreter does not find the environment's packages.
    (comfyui / "websockets").symlink_to(Path(_package("websockets")))

    result = run(endpoint, "comfyui/submit_seeds.py", comfyui, "m.safetensors", 1, 2)
    assert result.returncode == 0, result.stderr
    with GPUQueue(endpoint, api_key=KEY) as queue:
        for job_id, seed in zip(result.stdout.split(), (1, 2), strict=True):
            job = queue.wait(job_id, timeout=30, poll_interval=0.1)
            errors = queue.get_logs(job_id, stream="stderr").text
            assert (job.name, job.status) == (f"comfyui-seed-{seed}", "FAILED")
            assert "rejected workflow.json:\n  Node 4 (CheckpointLoaderSimple)" in errors


def _package(name: str) -> str:
    module = __import__(name)
    assert module.__file__
    return str(Path(module.__file__).parent)


def test_ltx2(endpoint: str, tmp_path: Path) -> None:  # noqa: F811
    result = run(endpoint, "ltx2/submit.py", tmp_path, "waves", tmp_path / "beach.mp4")
    assert result.returncode == 1
    assert "Missing model" in result.stderr


def test_asking_a_server(tmp_path: Path) -> None:
    (tmp_path / "prompts.txt").write_text("one\ntwo\n")
    shutil.copy(EXAMPLES / "llm" / "ask.py", tmp_path)
    result = subprocess.run(
        [
            *(sys.executable, "-m", "gpuqueue", "with-server"),
            *("--", sys.executable, "-c", SERVER, "{port}"),
            *("--", sys.executable, "ask.py", "m", "prompts.txt"),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "> one\nm heard one\n\n> two\nm heard two\n\n"
