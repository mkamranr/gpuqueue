<div align="center">

<img src="docs/images/logo.svg" alt="GPUQueue logo" width="96" height="96">

# GPUQueue

**Every AI workload. One GPU scheduler.**

Self-hosted, resource-aware job scheduling for GPU workloads on Linux and NVIDIA hardware.

[![tests](https://github.com/mkamranr/gpuqueue/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/mkamranr/gpuqueue/actions/workflows/tests.yml)
[![lint](https://github.com/mkamranr/gpuqueue/actions/workflows/lint.yml/badge.svg?branch=main)](https://github.com/mkamranr/gpuqueue/actions/workflows/lint.yml)
[![build](https://github.com/mkamranr/gpuqueue/actions/workflows/build.yml/badge.svg?branch=main)](https://github.com/mkamranr/gpuqueue/actions/workflows/build.yml)
[![Release](https://img.shields.io/github/v/release/mkamranr/gpuqueue?include_prereleases&sort=semver)](https://github.com/mkamranr/gpuqueue/releases)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab?logo=python&logoColor=white)](pyproject.toml)
[![Platform](https://img.shields.io/badge/platform-Linux%20%2B%20NVIDIA-76b900?logo=nvidia&logoColor=white)](docs/installation.md)
[![Docker](https://img.shields.io/badge/deploy-Docker-2496ed?logo=docker&logoColor=white)](#deployment-with-docker)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

[Why](#why-i-built-it) · [Benefits](#benefits) · [Deployment](#deployment-with-docker) · [Workers](#adding-more-gpu-servers-workers) · [Usage](#usage) · [Documentation](#documentation)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/dashboard-dark.png">
  <img src="docs/images/dashboard-light.png" alt="GPUQueue dashboard showing GPUs, the memory reserved by each job, and the waiting queue" width="820">
</picture>

</div>

## Why I built it

I run many GPU workloads on the same server: image and video generation, model experiments, training scripts, and
services that come and go. Each of them assumed it had the GPU to itself. When two started at the same time, one of them
crashed with an out-of-memory error, often well into a run, and I only found out later. Keeping track of what was
running where meant SSH sessions, `nvidia-smi`, and remembering which process belonged to what.

I wanted one place to send every GPU job to, with a scheduler that starts each job only when there is room for it,
keeps its logs and history, and lets me check on or stop it from anywhere. No Kubernetes, no Slurm, no cloud
service: one daemon on the machine that has the GPUs.

### How it helps me day to day

- **I submit and walk away.** Jobs queue up and start on their own as GPU memory frees up, instead of me timing them by hand.
- **Fewer crashed runs.** Jobs declare how much GPU memory they need, so two large jobs are no longer started on top of each other.
- **One view of the server.** The dashboard shows what is running, what is waiting and why, and live output, from my laptop.
- **Nothing is lost.** Every job's logs, exit codes, and history survive restarts, so I can see what happened overnight.
- **Clean stops.** Cancelling a job ends all of its processes before the GPU is handed to the next job.
- **Scriptable.** The same operations work from the CLI, the Python SDK, and the REST API, so other tools and agents can use the GPU safely.

## Benefits

| | |
| --- | --- |
| **Resource-aware scheduling** | Admits a job only when a GPU has enough free memory, combining what jobs declare with live NVML telemetry, including memory used by programs outside GPUQueue. |
| **No more OOM collisions** | Logical memory reservations and exclusive GPUs stop managed jobs from being started on top of each other. |
| **Explains every wait** | Each waiting job records, per GPU, why it cannot start yet. |
| **Fair ordering** | Priorities with aging so nothing starves, optional quotas per group, and small jobs may pass a blocked large one. |
| **Safe process control** | Jobs run in their own process group; cancel and timeout terminate the whole group, and the GPU is released only after termination is confirmed. |
| **Durable and recoverable** | SQLite-backed queue, history, and logs survive restarts and crashes; running processes are reconciled on startup. |
| **Runs anything** | Any command, unmodified: Python scripts, PyTorch, ComfyUI, model servers. No framework lock-in or code changes. |
| **Multi-GPU and multi-machine** | A job can request several GPUs at once, and remote workers can add other machines' GPUs to the same queue. |
| **Observable** | Web dashboard, Prometheus metrics, alert rules, Grafana dashboard, and webhooks when jobs finish. |
| **Secure by default** | API keys with roles (`monitor`, `viewer`, `submitter`, `admin`), audit trail, argument-vector execution without a shell, non-root container. |
| **Lightweight** | One daemon and one SQLite file. No Redis, no message broker, no Kubernetes. |

> [!NOTE]
> GPUQueue reserves memory logically; it does not limit what a process actually allocates. A job that uses more than it
> declared can still cause out-of-memory errors. Declare honestly, or use `--vram auto` to reserve from measured history.

## Deployment with Docker

The recommended way to run GPUQueue on a GPU server.

### 1. Prerequisites

- Linux host with an NVIDIA GPU and driver
- Docker Engine with Compose v2
- [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)

Verify that containers can see the GPU:

```bash
docker run --rm --gpus all ubuntu nvidia-smi
```

### 2. Get the code and start

```bash
git clone https://github.com/mkamranr/gpuqueue.git
cd gpuqueue
docker compose up -d --build
docker compose ps        # wait until the container is "healthy"
```

To use the prebuilt image from a [release](https://github.com/mkamranr/gpuqueue/releases) instead of building it:

```bash
docker pull ghcr.io/mkamranr/gpuqueue:1.0.0rc1
docker tag ghcr.io/mkamranr/gpuqueue:1.0.0rc1 gpuqueue
docker compose up -d --no-build
```

The API and dashboard listen on port **47613**. To use another port:

```bash
echo "GPUQUEUE_HOST_PORT=52981" > .env
docker compose up -d
```

### 3. Verify

```bash
docker compose exec gpuqueue gpuqueue status      # "GPU backend: ok"
docker compose exec gpuqueue gpuqueue gpu list    # your GPUs with memory and temperature
docker compose exec gpuqueue gpuqueue submit --vram 1 -- nvidia-smi
docker compose exec gpuqueue gpuqueue jobs list
```

### 4. Open the dashboard

Read the API key that was generated on first start:

```bash
docker compose exec gpuqueue cat /data/.local/share/gpuqueue/api_key
```

Then open `http://<server>:47613/` and sign in with it. The REST API reference is at `http://<server>:47613/api/v1/docs`.

### 5. Run your own workloads

Jobs run inside the container, which ships Python but no AI frameworks. Build the base image once, extend it with what
your jobs need, and mount your projects:

```bash
docker build -f docker/Dockerfile -t gpuqueue-base .
```

```dockerfile
# docker/Dockerfile.workloads
FROM gpuqueue-base
USER root
RUN pip install --no-cache-dir torch
USER gpuqueue
```

```yaml
# docker-compose.yml
services:
  gpuqueue:
    build:
      dockerfile: docker/Dockerfile.workloads
    volumes:
      - data:/data
      - /srv/projects:/srv/projects   # readable by uid 10001
```

The container's root filesystem is read-only: jobs can write to `/data`, `/tmp`, and mounted volumes.

### 6. Upgrade

```bash
git pull
docker compose up -d --build
```

The database is migrated automatically on start. Back up the `data` volume first.

### Security notes

- Every request needs an API key, but the daemon speaks plain HTTP. Restrict port 47613 with a firewall to trusted
  hosts, or put a TLS reverse proxy in front of it. To allow local access only, publish it as `127.0.0.1:47613:8765`.
- Jobs are trusted code: they run with the permissions of the container user and are not isolated from each other.
- The container runs as a non-root user, with no capabilities and no privileged mode.

See [Security](docs/security.md) for keys and roles, and [Installation](docs/installation.md) for a native systemd setup.

## Adding more GPU servers (workers)

One GPUQueue daemon can schedule jobs on the GPUs of other machines. Each extra machine runs a **worker** that connects to the
main daemon. There is still one queue, one dashboard, and one API: you submit everything to the main server, and GPUQueue picks
a machine with room.

```text
              ┌──────────────────────────────┐
  you ───────▶│ Main server: daemon, queue,  │◀──── HTTPS ──── Worker: gpu-box-2
              │ dashboard, its own GPUs      │◀──── HTTPS ──── Worker: gpu-box-3
              └──────────────────────────────┘
```

Workers connect out to the daemon, so they need no open port.

> [!IMPORTANT]
> - **Nothing is copied to workers.** Programs, models, and data must already exist on each worker at the paths the job uses (a shared filesystem helps).
> - Use the **same GPUQueue version** on the daemon and every worker.
> - **Do not** run a worker on the main server; the daemon already uses its own GPUs.
> - Anyone who may submit jobs can run commands on every worker. One job runs on one machine.
> - Remote workers have been tested with simulated GPUs on one machine, not yet between real machines.

### 1. Make the main daemon reachable from the worker

A worker refuses to send its token unencrypted to another machine. Choose one:

| Option | Worker connects to |
| --- | --- |
| **SSH tunnel** (simplest). On the worker, keep this running: `ssh -N -L 47613:127.0.0.1:47613 user@main-server` | `http://127.0.0.1:47613` |
| **TLS reverse proxy** (nginx, Caddy, Traefik) on the main server, forwarding to port 47613, allowing 1 MB request bodies | `https://gpu.example.com` |
| **Trusted VPN or private network**. On the worker, set `GPUQUEUE_WORKER__ALLOW_PLAIN_HTTP=true` | `http://<main-server>:47613` |

For a certificate from your own authority, set `GPUQUEUE_WORKER__CA_FILE=/path/to/ca.pem` on the worker.

### 2. Create a token on the main server

```bash
docker compose exec gpuqueue gpuqueue worker add gpu-box-2
```

This prints a one-time token. Keep it for the next step.

### 3. Start the worker on the new machine

**With Docker (recommended).** The machine needs the NVIDIA driver, Docker with Compose v2, and the NVIDIA Container Toolkit,
as for the [main server](#1-prerequisites):

```bash
git clone https://github.com/mkamranr/gpuqueue.git
cd gpuqueue
docker compose -f docker-compose.worker.yml build
docker compose -f docker-compose.worker.yml run --rm worker gpuqueue worker join http://127.0.0.1:47613
docker compose -f docker-compose.worker.yml up -d
docker compose -f docker-compose.worker.yml logs -f      # "worker.connected"
```

- The `join` address is the one from step 1; paste the token when asked. It is stored in the `worker-data` volume.
- For a private network without TLS, first run `echo "GPUQUEUE_WORKER_ALLOW_PLAIN_HTTP=true" > .env`.
- Mount the folders that jobs use under `volumes:` in `docker-compose.worker.yml`, at the same paths as on the main
  server. As there, jobs run inside the container: extend the image with the frameworks they need (step 5 above).
- The container uses the host's network (it opens no port) and the host's `/etc/machine-id`, so it keeps its identity
  when it is recreated. An SSH tunnel from step 1 must keep running on the host, for example with `autossh` or a systemd unit.
- To upgrade: `git pull && docker compose -f docker-compose.worker.yml up -d --build`, at the same time as the main server.

**Without Docker.** With the NVIDIA driver and Python 3.12+, as the user that jobs should run as:

```bash
git clone https://github.com/mkamranr/gpuqueue.git
cd gpuqueue
uv sync                                              # or: python3.12 -m venv .venv && .venv/bin/pip install .
uv run gpuqueue worker join http://127.0.0.1:47613   # paste the token when asked
uv run gpuqueue worker run
```

For permanent use, install [`deploy/gpuqueue-worker.service`](deploy/gpuqueue-worker.service) as a systemd service (see
[Installation](docs/installation.md#native)).

### 4. Check and submit

```bash
docker compose exec gpuqueue gpuqueue worker list     # the new worker shows as "online" with its GPUs
```

```bash
gpuqueue submit --worker gpu-box-2 --vram 12 --working-dir /srv/project -- python render.py   # on that machine
gpuqueue submit --worker any --vram 12 --working-dir /srv/project -- python render.py         # wherever there is room
gpuqueue submit --worker local --vram 12 -- python render.py                                  # on the main server
```

The dashboard shows every machine and its GPUs.

### Managing workers

| Command | Purpose |
| --- | --- |
| `gpuqueue worker list` / `worker inspect NAME` | Status, GPUs, and jobs of each worker |
| `gpuqueue worker disable NAME` / `enable NAME` | Stop or allow new jobs; running jobs continue |
| `gpuqueue worker renew-token NAME` | Replace a leaked token, then `worker join` again on that machine |
| `gpuqueue worker remove NAME` | Remove a worker with no jobs (`--force` if the machine is gone for good) |

If a connection breaks, jobs on the worker keep running and results are caught up afterwards. See [Workers](docs/workers.md)
for failure handling and settings.

## Usage

To use the CLI and Python SDK from another machine, install the client from PyPI, where GPUQueue is published as
`gpuqueue-scheduler` (`pip install gpuqueue` fetches an unrelated project):

```bash
pip install gpuqueue-scheduler
```

### Command line

```bash
gpuqueue submit --name train --vram 12 --priority high --retries 2 -- python train.py
gpuqueue submit --gpus 2 --vram 20 -- torchrun --nproc-per-node 2 train.py
gpuqueue submit job.yaml
gpuqueue jobs list --status running
gpuqueue jobs logs JOB_ID --follow
gpuqueue jobs cancel JOB_ID
gpuqueue gpu list
```

From another machine, point the CLI at the server with `GPUQUEUE_ENDPOINT=http://<server>:47613` and
`GPUQUEUE_API_KEY=<key>`.

### Python SDK

```python
from gpuqueue import GPUQueue

with GPUQueue(endpoint="http://<server>:47613", api_key="...") as queue:
    job = queue.submit(["python", "generate.py"], name="video", vram_gb=12)
    result = queue.wait(job.id)
    print(result.status)
    print(queue.get_logs(job.id).text)
```

### Job file

```yaml
name: video-generation
command: ["python", "generate.py", "--prompt", "A mountain landscape"]
working_dir: /srv/projects/video
resources:
  vram_gb: 12
priority: normal
execution:
  timeout_seconds: 3600
  retries: 1
```

More examples, including progress reporting, PyTorch, and ComfyUI, are in [`examples/`](examples).

## How it works

```mermaid
flowchart LR
    clients["Dashboard · CLI · Python SDK"] --> api["REST API"]
    api --> queue[("Queue<br>SQLite")]
    queue --> scheduler["Scheduler"]
    nvml["GPU telemetry<br>NVML"] --> scheduler
    scheduler --> supervisor["Supervisor"]
    supervisor --> job["Your process"]
    worker["Workers on other machines<br>(optional)"] --> api
```

1. A job is submitted with the GPU memory it needs and is stored durably.
2. The scheduler orders jobs by priority and waiting time, and checks every GPU's free memory and existing reservations.
3. When a GPU fits, it reserves the memory and starts the job in its own process group with `CUDA_VISIBLE_DEVICES` set.
4. Output is written to per-attempt log files; progress, exit code, and events are recorded.
5. When the process group has exited, the reservation is released and the next job can start.

## Documentation

| Guide | Contents |
| --- | --- |
| [Installation](docs/installation.md) | Docker and native systemd setup |
| [Configuration](docs/configuration.md) | Every setting and environment variable |
| [Command line](docs/cli.md) · [Python SDK](docs/sdk.md) · [REST API](docs/api.md) · [Dashboard](docs/dashboard.md) | Using GPUQueue |
| [Scheduler](docs/scheduler.md) · [Running jobs](docs/execution.md) | Admission, priorities, quotas, pausing, process lifecycle |
| [Workers](docs/workers.md) | Adding GPUs from other machines |
| [Integrations](docs/integrations.md) | PyTorch, ComfyUI, Hugging Face, model servers, MCP for AI agents |
| [Monitoring](docs/observability.md) · [Plugins](docs/plugins.md) | Prometheus, Grafana, alerts, webhooks, extensions |
| [Security](docs/security.md) | Keys and roles, threat model, remote access |
| [Architecture](docs/architecture.md) · [Compatibility](docs/compatibility.md) | Internals and versioning promise |
| [Troubleshooting](docs/troubleshooting.md) | Common problems |

## Project status

Version `1.0.0rc1` is feature-complete and has passed the full acceptance scenario on a real NVIDIA RTX A6000, running in
the Docker image. Results are tracked in [Acceptance](docs/acceptance.md), and known limitations in the
[Changelog](CHANGELOG.md).

## Contributing

Contributions and real-GPU test reports are welcome; see [Contributing](CONTRIBUTING.md). Please report security
issues privately as described in [Security policy](SECURITY.md).

## License

Copyright © 2026 mkamranr.

Licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE) for attribution.
