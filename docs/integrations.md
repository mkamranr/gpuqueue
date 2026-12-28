# Integrations

Any command can be a job as it is. What is described here makes some programs fit better: they show progress, stay within the
memory they declared, or start and stop a server around the work.

| For | Use |
| --- | --- |
| [Your own Python or PyTorch code](#python-and-pytorch) | `gpuqueue.integrations.job` and `.pytorch` |
| [ComfyUI](#comfyui) | `gpuqueue comfyui` |
| [LTX-2](#ltx-2) | Its own command, with [`examples/ltx2`](../examples/ltx2/submit.py) |
| [Hugging Face models](#hugging-face) | [`examples/huggingface`](../examples/huggingface/generate.py) |
| [vLLM, llama.cpp, and other servers](#model-servers) | `gpuqueue with-server` |
| [AI agents](#ai-agents-mcp) | `gpuqueue mcp` |

Some need an optional part of GPUQueue, `comfyui` or `mcp`. Install it from GPUQueue's source directory, where `uv sync` has
already done so:

```bash
pip install ".[comfyui,mcp]"
```

> From PyPI, use `pip install "gpuqueue-scheduler[comfyui,mcp]"`. `pip install gpuqueue` fetches an unrelated package.

> **Not yet tried on a real GPU.** What was tested, and how, is listed [below](#what-was-tested).

## Python and PyTorch

Install GPUQueue, from its source directory, in the environment of your program too. `gpuqueue/integrations/job.py` needs only the standard library, so
you can also copy that one file. Outside GPUQueue, all of this does nothing.

```python
from gpuqueue.integrations.job import report_progress, track
from gpuqueue.integrations.pytorch import limit_memory, suggest_vram_gb

limit_memory()  # before using the GPU

for batch in track(loader):  # reports progress after each item
    ...

report_progress(50, "Halfway")  # or do it yourself

print(suggest_vram_gb())  # at the end: a value for --vram next time
```

- `limit_memory()` makes PyTorch raise an out-of-memory error **in this job** when it exceeds what the job declared, instead of
  taking memory promised to others. 512 MB of the declaration are set aside for what CUDA itself needs. Memory that other
  libraries allocate is not limited.
- `suggest_vram_gb()` is based on the most that PyTorch held in this run. Larger inputs can need more.
- Progress is sent at most once a second, and a failure to send it never disturbs the job.

- With several GPUs, the limit applies to each, and the suggestion is per GPU.

A complete script: [`examples/pytorch/train_with_helpers.py`](../examples/pytorch/train_with_helpers.py).

### Pausing

A program that can save its work and continue from it can give up its GPU [when asked](scheduler.md#pausing):

```python
import sys
from gpuqueue.integrations.job import PAUSED_EXIT_CODE, pause_requested

state = load_checkpoint_if_there_is_one()
for step in range(state.step, steps):
    ...
    if pause_requested():  # asks the daemon at most once a second
        save_checkpoint(state)
        sys.exit(PAUSED_EXIT_CODE)
```

Submit it with `--pausable`. When it is resumed, the same command runs again. A complete program, which writes its state so that a
crash cannot damage it: [`examples/pausing/count.py`](../examples/pausing/count.py).

## ComfyUI

This needs the optional part `comfyui`. Export a workflow from ComfyUI in the **API format**, then:

```bash
gpuqueue submit --vram 12 -- gpuqueue comfyui portrait.json --comfyui ~/ComfyUI --set 3.seed=42
```

The job starts its own ComfyUI without the web page, runs the workflow, prints the files it saved, and stops ComfyUI, so that its
memory is really free for the next job. The job fails, with the reason, if the workflow does.

- Several workflows can be given. They run one after another, and models stay loaded in between.
- `--set NODE.INPUT=VALUE` changes an input, as often as needed. The node is its number in the file.
- ComfyUI's Python is taken from its `.venv` or `venv`; otherwise use `--python`. GPUQueue need not be installed there.
- `--output-dir` changes where files are saved. Everything after a further `--` goes to ComfyUI: `-- --lowvram`.
- ComfyUI likes to fill the GPU. It is told, with its `--reserve-vram`, to leave alone what is free at the start beyond the job's
  own share. That is a request, not a guarantee.

A ComfyUI that you started yourself is not affected by any of this, and its memory counts as used.

Queue a job per seed: [`examples/comfyui`](../examples/comfyui/submit_seeds.py).

## LTX-2

LTX-2's own command needs no adapter. [`examples/ltx2/submit.py`](../examples/ltx2/submit.py) finds the models where LTX-2's
README puts them and queues a video:

```bash
python examples/ltx2/submit.py /path/to/LTX-2 "Waves roll onto a beach at sunset." beach.mp4
```

Its 24 GB are an assumption. Watch the first job in the [dashboard](dashboard.md) and adjust them.

## Hugging Face

[`examples/huggingface/generate.py`](../examples/huggingface/generate.py) answers a file of prompts with any causal language
model:

```bash
gpuqueue submit --vram 8 -- /path/to/venv/bin/python generate.py Qwen/Qwen3-0.6B prompts.txt answers.jsonl
```

- Jobs do not inherit your environment. Pass `--env HF_HOME` if your cache is not in the usual place, and `--env HF_TOKEN` for
  gated models. The value is stored [unencrypted](security.md) with the job; logging in once as the daemon's user avoids that.
- Downloads count as run time and hold the GPU. Fetch large models beforehand with `hf download`.

## Model servers

**A batch of requests** needs a server only for as long as it takes:

```bash
gpuqueue submit --vram 16 -- \
  gpuqueue with-server \
  -- vllm serve Qwen/Qwen3-8B --port {port} --gpu-memory-utilization {gpu_fraction} \
  -- python ask.py Qwen/Qwen3-8B prompts.txt
```

This starts the server on a free port, waits until it is ready, runs the client, and stops the server. The job ends with the
client's exit code, or fails if the server ends first.

| In either command | Becomes |
| --- | --- |
| `{port}`, `{url}` | The port, and `http://127.0.0.1:PORT`. The client also gets the latter as `GPUQUEUE_SERVER_URL` |
| `{gpu_count}` | The number of the job's GPUs, for example for vLLM's `--tensor-parallel-size` |
| `{gpu_fraction}` (server only) | The job's share of its GPU, such as `0.666` |

`--ready` is the path that answers once the server is ready, by default `/health`, which suits vLLM and llama.cpp's
`llama-server`. `--ready-timeout` is 30 minutes.

> vLLM takes nearly the whole GPU unless `--gpu-memory-utilization` says otherwise. Always pass `{gpu_fraction}`, or submit with
> `--exclusive`.

For llama.cpp: `-- llama-server -m model.gguf --port {port} -- python ask.py any prompts.txt`. The client in these examples is
[`examples/llm/ask.py`](../examples/llm/ask.py).

**A server that stays** is an ordinary job with a long time limit. It holds its memory until you cancel it, and other jobs are
scheduled around it:

```bash
gpuqueue submit --name llm --vram 16 --timeout 604800 -- llama-server -m /models/model.gguf --port 8080
```

Servers started here have no password unless you give them one. They listen on this machine only, where every local user can reach
them.

## AI agents (MCP)

`gpuqueue mcp` lets an agent look after jobs over the [Model Context Protocol](https://modelcontextprotocol.io).
It needs the optional part `mcp`.

For Claude Code:

```bash
claude mcp add gpuqueue -- /path/to/venv/bin/gpuqueue mcp
```

Other programs take the same command in their own configuration:

```json
{"mcpServers": {"gpuqueue": {"command": "/path/to/venv/bin/gpuqueue", "args": ["mcp"]}}}
```

The agent can then see the queue and why jobs wait, GPUs, jobs, their history and output, and wait for a job.

It can also estimate how much memory a job needs. With `--allow-changes` it can submit, cancel, retry, pause, and resume jobs.

> **Submitting means running any command as the daemon's user.** An agent can be misled by what it reads, including the output of
> jobs. Use `--allow-changes` only with a program that asks you before each action, or where you would let the agent use a shell.

For an agent that must not change anything, set `GPUQUEUE_API_KEY` to a [key](security.md#keys-and-roles) with the role `viewer`. The daemon then
refuses changes whatever the agent tries.

The address and key are found as for [every other command](cli.md#connecting).

## In Docker or with systemd

Jobs run where the daemon runs, so ComfyUI, vLLM, and `gpuqueue` itself must be installed there. If a job cannot find `gpuqueue`,
give its full path.

## What was tested

| Integration | Tested with | Not tested |
| --- | --- | --- |
| Python helpers | Real jobs | |
| PyTorch helpers | PyTorch on the CPU; the memory functions against a stand-in | Limits on a GPU |
| ComfyUI | The real ComfyUI (December 2026) on the CPU, with small workflows, errors, and cancelling | Large models; the memory request on a GPU |
| LTX-2 | LTX-2's real command, which accepted all options and stopped at empty model files | Generating a video |
| Hugging Face | transformers 5.27 on the CPU, with a tiny random model | Downloads; a GPU |
| `with-server` | The real `transformers serve` on the CPU, with a tiny random model | vLLM and llama.cpp, whose options were taken from their documentation |
| MCP | The official client library | Particular agents |
