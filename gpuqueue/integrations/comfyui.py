"""Running ComfyUI workflows as a job.

ComfyUI is started for the job and stopped after it, so that its memory is really free for the next
one. Models stay loaded between the workflows of one job.
"""

import json
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, Final

import websockets.exceptions
import websockets.sync.client

from gpuqueue.integrations.gpu import read_memory_share
from gpuqueue.integrations.job import report_progress
from gpuqueue.integrations.server import (
    IntegrationError,
    check_alive,
    free_port,
    running_server,
)

type Workflow = dict[str, dict[str, Any]]

_RESERVE_OPTION: Final = "--reserve-vram"
_local = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def load_workflow(path: Path) -> Workflow:
    """Read a workflow in ComfyUI's API format."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise IntegrationError(f"Cannot read '{path}': {exc.strerror}.") from None
    except ValueError:
        raise IntegrationError(f"'{path}' is not valid JSON.") from None
    if isinstance(data, dict) and isinstance(data.get("nodes"), list):
        raise IntegrationError(
            f"'{path}' was saved for editing. Export it from ComfyUI in the API format instead."
        )
    if (
        not isinstance(data, dict)
        or not data
        or not all(isinstance(node, dict) and "class_type" in node for node in data.values())
    ):
        raise IntegrationError(f"'{path}' is not a ComfyUI workflow in the API format.")
    return data


def set_inputs(workflow: Workflow, assignments: Iterable[str]) -> None:
    """Apply assignments such as ``6.text=a red fox`` or ``3.seed=42``."""
    for assignment in assignments:
        target, separator, text = assignment.partition("=")
        node_id, dot, name = target.partition(".")
        if not (separator and dot and name):
            raise IntegrationError(f"'{assignment}' does not look like NODE.INPUT=VALUE.")
        inputs = workflow.get(node_id, {}).get("inputs")
        if not isinstance(inputs, dict) or name not in inputs:
            raise IntegrationError(f"The workflow has no input '{name}' on a node '{node_id}'.")
        current = inputs[name]
        if isinstance(current, list):
            raise IntegrationError(f"'{target}' is connected to another node and cannot be set.")
        if isinstance(current, str):
            inputs[name] = text  # Even if it looks like a number.
            continue
        try:
            inputs[name] = json.loads(text)
        except ValueError:
            raise IntegrationError(
                f"'{target}' is {json.dumps(current)} in the workflow, "
                f"so its value must be written as in JSON."
            ) from None


def find_python(directory: Path) -> str:
    for name in (".venv", "venv"):
        if (python := directory / name / "bin" / "python").exists():
            return str(python)
    return "python3"


def run_workflows(
    workflows: Sequence[tuple[str, Workflow]],
    *,
    directory: Path,
    python: str | None,
    output_directory: Path | None,
    options: Sequence[str],
    timeout: float,
    announce: Callable[[str], None],
) -> list[Path]:
    """Run the workflows one after another and return the files they saved."""
    directory = directory.expanduser().resolve()
    if not (directory / "main.py").is_file():
        raise IntegrationError(f"'{directory}' does not contain ComfyUI's main.py.")
    output = (output_directory or directory / "output").expanduser().resolve()
    port = free_port()
    command = [python or find_python(directory), "main.py"]
    command += ["--listen", "127.0.0.1", "--port", str(port), "--disable-auto-launch"]
    command += ["--output-directory", str(output)]
    if not any(option.split("=")[0] == _RESERVE_OPTION for option in options):
        # ComfyUI otherwise fills whatever is free, including what was promised to other jobs.
        if share := read_memory_share():
            command += [_RESERVE_OPTION, f"{max(share.leave_free_mb / 1024, 0.4):.2f}"]
        else:
            announce("The job's share of GPU memory is unknown, so ComfyUI may use all of it.")
    command += options

    address = f"127.0.0.1:{port}"
    saved: list[Path] = []
    with running_server(
        command, ready_url=f"http://{address}/system_stats", timeout=timeout, cwd=directory
    ) as server:
        client_id = uuid.uuid4().hex
        try:
            with websockets.sync.client.connect(
                f"ws://{address}/ws?clientId={client_id}", proxy=None, max_size=None
            ) as socket:
                for index, (name, workflow) in enumerate(workflows):
                    announce(f"Running {name}")

                    def show(part: float, index: int = index, name: str = name) -> None:
                        report_progress(100 * (index + part) / len(workflows), name)

                    prompt_id = _submit(address, client_id, name, workflow)
                    while (entry := _find(address, prompt_id)) is None:
                        check_alive(server)
                        _follow(socket, prompt_id, len(workflow), show)
                    _check(name, entry)
                    files = _saved_files(entry, output)
                    for file in files:
                        announce(f"Saved {file}")
                    saved += files
                    report_progress(100 * (index + 1) / len(workflows), name)
        except (OSError, websockets.exceptions.WebSocketException) as exc:
            time.sleep(0.5)  # If it crashed, its exit code says more than the broken connection.
            check_alive(server)
            raise IntegrationError(f"Lost the connection to ComfyUI: {exc}.") from None
    return saved


def _submit(address: str, client_id: str, name: str, workflow: Workflow) -> str:
    request = urllib.request.Request(
        f"http://{address}/prompt",
        json.dumps({"prompt": workflow, "client_id": client_id}).encode(),
        {"Content-Type": "application/json"},
    )
    try:
        with _local.open(request, timeout=60) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise
        raise IntegrationError(f"ComfyUI rejected {name}:\n{_explain(exc.read())}") from None
    for node_id, problem in (answer.get("node_errors") or {}).items():
        # ComfyUI would leave out this branch and call the rest a success.
        raise IntegrationError(f"ComfyUI rejected {name}:\n{_describe_node(node_id, problem)}")
    prompt_id: str = answer["prompt_id"]
    return prompt_id


def _explain(body: bytes) -> str:
    try:
        answer = json.loads(body)
        nodes = [_describe_node(*item) for item in (answer.get("node_errors") or {}).items()]
        error = answer["error"]
        return "\n".join(nodes) or f"  {error['message']} {error.get('details') or ''}".rstrip()
    except (ValueError, KeyError, TypeError, AttributeError):
        return "  " + body[:500].decode(errors="replace")


def _describe_node(node_id: str, problem: dict[str, Any]) -> str:
    details = "; ".join(
        f"{error.get('message')}: {error.get('details')}" for error in problem.get("errors", [])
    )
    return f"  Node {node_id} ({problem.get('class_type')}): {details}"


def _find(address: str, prompt_id: str) -> dict[str, Any] | None:
    with _local.open(f"http://{address}/history/{prompt_id}", timeout=60) as response:
        entry: dict[str, Any] | None = json.load(response).get(prompt_id)
    return entry


def _follow(
    socket: websockets.sync.client.ClientConnection,
    prompt_id: str,
    node_count: int,
    show: Callable[[float], None],
) -> None:
    """Pass on progress until the workflow seems to be over, or for two seconds."""
    deadline = time.monotonic() + 2
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            message = socket.recv(timeout=remaining)
        except TimeoutError:
            return
        if isinstance(message, bytes):
            continue  # A preview image.
        event = json.loads(message)
        data = event.get("data") or {}
        if data.get("prompt_id") != prompt_id:
            continue
        if event["type"] == "executing" and data.get("node") is None:
            return
        if event["type"] == "progress_state":
            states = data.get("nodes", {}).values()
            done = sum(min(state["value"] / (state["max"] or 1), 1) for state in states)
            show(min(done / node_count, 1))


def _check(name: str, entry: dict[str, Any]) -> None:
    status = entry.get("status") or {}
    if status.get("status_str") == "success":
        return
    for event, data in status.get("messages", []):
        if event == "execution_error":
            raise IntegrationError(
                f"{name} failed in node {data.get('node_id')} ({data.get('node_type')}): "
                f"{str(data.get('exception_message')).strip()}"
            )
    raise IntegrationError(f"{name} was interrupted.")


def _saved_files(entry: dict[str, Any], output: Path) -> list[Path]:
    return [
        output / item.get("subfolder", "") / item["filename"]
        for node in entry.get("outputs", {}).values()
        for items in node.values()
        if isinstance(items, list)
        for item in items
        if isinstance(item, dict) and item.get("type") == "output" and "filename" in item
    ]
