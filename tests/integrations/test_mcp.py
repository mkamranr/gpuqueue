"""The MCP server, through the protocol, against a real daemon with a fake GPU."""

import os
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

from gpuqueue.integrations.mcp import MAX_OUTPUT_CHARACTERS, create_server
from gpuqueue.sdk import GPUQueue
from tests.integration.conftest import endpoint, gpu_uuids  # noqa: F401 - a fixture
from tests.integration.support import KEY

pytestmark = pytest.mark.anyio

READ_ONLY = {
    "estimate_memory",
    "get_queue",
    "list_gpus",
    "list_workers",
    "list_jobs",
    "get_job",
    "get_job_events",
    "get_job_output",
    "wait_for_job",
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def queue(endpoint: str) -> Iterator[GPUQueue]:  # noqa: F811
    with GPUQueue(endpoint, api_key=KEY) as client:
        yield client


@pytest.fixture
async def client(queue: GPUQueue) -> AsyncIterator[Client]:
    async with Client(create_server(queue, allow_changes=True)) as connection:
        yield connection


async def call(client: Client, tool: str, /, **arguments: Any) -> Any:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    return result.structured_content


async def failure(client: Client, name: str, **arguments: Any) -> str:
    result = await client.call_tool(name, arguments)
    assert result.is_error
    assert isinstance(result.content[0], TextContent)
    return result.content[0].text


async def test_changes_must_be_allowed(queue: GPUQueue) -> None:
    async with Client(create_server(queue, allow_changes=False)) as client:
        tools = (await client.list_tools()).tools
        assert {tool.name for tool in tools} == READ_ONLY
        assert all(tool.annotations and tool.annotations.read_only_hint for tool in tools)
        assert "--allow-changes" in (client.instructions or "")
        await failure_or_unknown(client)
    assert queue.list_jobs().pagination.total == 0


async def failure_or_unknown(client: Client) -> None:
    try:
        result = await client.call_tool(
            "submit_job", {"command": ["true"], "vram_gb": 1, "working_dir": "/"}
        )
    except Exception:
        return
    assert result.is_error


async def test_a_job_from_submission_to_output(client: Client, tmp_path: Path) -> None:
    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(tools) == READ_ONLY | {
        *("submit_job", "cancel_job", "retry_job", "pause_job", "resume_job")
    }
    hints = tools["cancel_job"].annotations
    assert hints
    assert hints.destructive_hint
    assert not hints.read_only_hint

    code = "import sys; print('hello'); sys.exit('no such model')"
    job = await call(
        client,
        "submit_job",
        command=[sys.executable, "-c", code],
        vram_gb=1,
        working_dir=str(tmp_path),
        name="agent",
    )
    over = await call(client, "wait_for_job", job_id=job["id"])
    assert (over["status"], over["latest_attempt"]["exit_code"]) == ("FAILED", 1)
    assert await call(client, "get_job_output", job_id=job["id"]) == {"result": "hello\n"}
    errors = await call(client, "get_job_output", job_id=job["id"], stream="stderr")
    assert errors == {"result": "no such model\n"}
    events = await call(client, "get_job_events", job_id=job["id"])
    assert events["items"][0]["event_type"] == "job.submitted"
    listed = await call(client, "list_jobs", status=["FAILED"])
    assert [item["name"] for item in listed["items"]] == ["agent"]
    assert (await call(client, "retry_job", job_id=job["id"]))["id"] == job["id"]


async def test_waiting_jobs_are_explained(client: Client) -> None:
    gpus = (await call(client, "list_gpus"))["result"]
    sleeper = {"command": ["sleep", "60"], "working_dir": "/", "exclusive": True, "vram_gb": 1}
    first = await call(client, "submit_job", **sleeper)
    running = await call(client, "wait_for_job", job_id=first["id"], timeout_seconds=1)
    assert running["status"] == "RUNNING"
    second = await call(client, "submit_job", **sleeper)
    queue = await call(client, "get_queue")
    assert [item["job"]["id"] for item in queue["assigned"]] == [first["id"]]
    (waiting,) = queue["waiting"]
    assert waiting["job"]["id"] == second["id"]
    assert waiting["gpus"][0]["gpu"] == gpus[0]["uuid"]
    for job in (second, first):
        await call(client, "cancel_job", job_id=job["id"])
        over = await call(client, "wait_for_job", job_id=job["id"])
        assert over["status"] == "CANCELLED"


async def test_long_output_is_cut(client: Client) -> None:
    command = [sys.executable, "-c", "print('x' * 50000 + 'end')"]
    job = await call(client, "submit_job", command=command, vram_gb=1, working_dir="/")
    await call(client, "wait_for_job", job_id=job["id"])
    text = (await call(client, "get_job_output", job_id=job["id"]))["result"]
    assert len(text) < MAX_OUTPUT_CHARACTERS + 100
    assert text.startswith("[earlier output left out]")
    assert text.endswith("end\n")


async def test_errors_reach_the_agent(client: Client) -> None:
    assert "not found" in (await failure(client, "get_job", job_id="nope")).lower()
    assert "empty" in await failure(client, "get_job", job_id="")
    wrong = {"command": ["true"], "vram_gb": 1, "working_dir": "relative"}
    assert "working_dir" in await failure(client, "submit_job", **wrong)


async def test_as_a_program(endpoint: str) -> None:  # noqa: F811
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "gpuqueue", "mcp"],
        env=os.environ | {"GPUQUEUE_ENDPOINT": endpoint, "GPUQUEUE_API_KEY": KEY},
    )
    async with Client(stdio_client(server)) as client:
        assert {tool.name for tool in (await client.list_tools()).tools} == READ_ONLY
        assert (await call(client, "list_gpus"))["result"][0]["uuid"] == "GPU-a"
