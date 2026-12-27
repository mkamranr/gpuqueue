<div align="center">

# GPUQueue

**Every AI workload. One GPU scheduler.**

A small, self-hosted daemon that queues your GPU jobs and starts each one when there is room for it.

![Version 0.3.0](https://img.shields.io/badge/version-0.3.0-orange)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab?logo=python&logoColor=white)
![Linux and NVIDIA](https://img.shields.io/badge/platform-Linux%20%2B%20NVIDIA-76b900?logo=nvidia&logoColor=white)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

[Quickstart](#quickstart) · [Screenshots](#screenshots) · [Installation](docs/installation.md) · [Dashboard](docs/dashboard.md) · [Python SDK](docs/sdk.md) · [Command line](docs/cli.md) · [REST API](docs/api.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/dashboard-dark.png">
  <img src="docs/images/dashboard-light.png" alt="The dashboard: two GPUs with the memory each job reserved, waiting jobs drawn to the same scale, and the last hour of memory use and load" width="820">
</picture>

</div>

> [!IMPORTANT]
> **Not yet validated on real NVIDIA hardware.** Tested with simulated GPUs only; see [Acceptance](docs/acceptance.md).

## Why

Several programs that share a GPU do not know about each other. They start whenever they like, run out of memory, and take
each other down. With GPUQueue, each job says how much GPU memory it needs and waits until there is room.

## Features

- **Resource-aware:** considers both what jobs declared and what the GPU reports, including programs outside GPUQueue.
- **Explains itself:** every waiting job records why, for each GPU.
- **Fair:** priorities, with waiting jobs rising over time. Small jobs can pass a large one that does not fit.
- **Runs anything:** any command, unmodified. No framework or code change is needed.
- **Fits in:** [integrations](docs/integrations.md) for PyTorch, ComfyUI, LTX-2, Hugging Face, model servers, and AI agents.
- **Cleans up:** cancelling or timing out ends all of a job's processes, and only then is the GPU given to the next.
- **Durable:** jobs, history, and output survive restarts and crashes.
- **Easy to watch:** a web dashboard shows what runs, what waits and why, live output, and history.
- **Self-contained:** one daemon and one SQLite file. Dashboard, command line, Python SDK, and REST API.

GPUQueue **does not limit** how much memory a job really uses, so it cannot prevent every out-of-memory error.

## Screenshots

From a real daemon with two **simulated** GPUs, stand-in job scripts, and made-up history.

**Follow a job in the dashboard,** stop it, or try it again

<img src="docs/images/dashboard-job.png" alt="A running job with its progress, live output, and what happened to it" width="820">

**Look back at how jobs ended,** and how long they waited and ran

<img src="docs/images/dashboard-history.png" alt="History: jobs per day by outcome, usual wait and run times, and time jobs ran on each GPU" width="820">

**Submit from the command line**

<img src="docs/images/queue.png" alt="Three submitted jobs: two are running and the third is waiting for GPU memory" width="820">

**See every GPU and what is reserved on it**

<img src="docs/images/status.png" alt="gpuqueue status showing the daemon, job counts, and two GPUs" width="820">

**Ask why a job is waiting:** the reason is recorded for each GPU

<img src="docs/images/waiting.png" alt="Events of a waiting job, showing required and available memory on both GPUs" width="820">

**Cancel a job, and the next one starts** once the GPU is really free

<img src="docs/images/cancel.png" alt="A cancelled job, after which the waiting job is running" width="820">

**Follow the output live**

<img src="docs/images/logs.png" alt="Submitting a job and following its output until it completes" width="820">

<details>
<summary><b>Browse the REST API</b> at <code>/api/v1/docs</code></summary>
<br>
<img src="docs/images/api.png" alt="Interactive reference listing the system, jobs, queue, and gpus endpoints" width="820">
</details>

## Requirements

One Linux machine with NVIDIA GPUs and driver, and Python 3.12 or newer. A job uses one GPU. The daemon also starts without a
GPU, but then jobs only wait.

## Installation

For permanent use, [install it](docs/installation.md) as a systemd service or with Docker. To try it from a copy of the source,
with [uv](https://docs.astral.sh/uv/):

```bash
uv sync
```

## Quickstart

Start the daemon. It creates its database and API key, and runs until you stop it:

```bash
uv run gpuqueue serve
```

In another terminal, check that `GPU backend` says `ok`, and submit a job. This prints its ID:

```bash
uv run gpuqueue status
```

```bash
uv run gpuqueue submit --vram 1 -- nvidia-smi
```

```bash
uv run gpuqueue jobs logs --follow JOB_ID
```

Or watch it at <http://127.0.0.1:8765>, the [dashboard](docs/dashboard.md). Sign in with the key from
`~/.local/share/gpuqueue/api_key`.

If something does not work, see [Troubleshooting](docs/troubleshooting.md).

## Python

```bash
export GPUQUEUE_API_KEY="$(cat ~/.local/share/gpuqueue/api_key)"
```

```python
from gpuqueue import GPUQueue

with GPUQueue() as queue:
    job = queue.submit(["nvidia-smi"], vram_gb=1)
    print(queue.wait(job.id).status)
    print(queue.get_logs(job.id).text)
```

More in [Python SDK](docs/sdk.md).

## Command line

```bash
gpuqueue submit --vram 12 --priority high --retries 2 -- .venv/bin/python train.py
gpuqueue submit job.yaml
gpuqueue jobs list --status running
gpuqueue jobs wait JOB_ID && echo done
gpuqueue gpu list
```

More in [Command line](docs/cli.md). [`examples/`](examples) has a job file, progress reporting, priorities, a PyTorch script,
and a wrapper for shell scripts.

## Configuration

Works without any. Settings come from `~/.config/gpuqueue/config.yaml`, environment variables, and options; see
[Configuration](docs/configuration.md).

## How it works

```mermaid
flowchart LR
    clients["Dashboard · CLI · Python SDK"] --> api["REST API"]
    api --> queue[("Queue<br>SQLite")]
    queue --> scheduler["Scheduler"]
    nvml["GPU telemetry<br>NVML"] --> scheduler
    scheduler --> supervisor["Supervisor"]
    supervisor --> job["Your process"]
```

The scheduler reserves memory before a job starts and releases it only once its processes are confirmed gone.

| Guide | About |
| --- | --- |
| [Installation](docs/installation.md) | systemd and Docker |
| [Configuration](docs/configuration.md) | Every setting |
| [Integrations](docs/integrations.md) | PyTorch, ComfyUI, LTX-2, Hugging Face, model servers, AI agents |
| [Dashboard](docs/dashboard.md), [Command line](docs/cli.md), [Python SDK](docs/sdk.md), [REST API](docs/api.md) | Using it |
| [Scheduler](docs/scheduler.md), [Running jobs](docs/execution.md) | What happens to a job, and why |
| [Architecture](docs/architecture.md) | How the code is organised |
| [Security](docs/security.md) | What is protected, and what is not |
| [Troubleshooting](docs/troubleshooting.md) | When something does not work |

## Security

- GPUQueue is **not a sandbox**. Jobs run with all the permissions of the daemon's user, so run it under a dedicated,
  non-root account.
- The API needs a key, which is generated on first start. Whoever has it can run commands as that user.
- The daemon binds to loopback unless `security.allow_remote_access` is set. It speaks plain HTTP, so put a TLS proxy
  in front of it.
- Jobs are not isolated from each other and can read the API key.

[Security](docs/security.md) has the details and explains safe remote access.

## Roadmap

Not started, and in no promised order: jobs with several GPUs;
quotas; remote workers. [Changelog](CHANGELOG.md) lists the current limitations.

## Contributing

See [Contributing](CONTRIBUTING.md). Reports from real GPUs are the most useful contribution at the moment. Report
vulnerabilities [privately](SECURITY.md).

## License

[Apache-2.0](LICENSE)
