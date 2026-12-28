# Changelog

## 1.0.0rc2

- **Published on PyPI as `gpuqueue-scheduler`**, because the name `gpuqueue` belongs to an unrelated project. Install with
  `pip install gpuqueue-scheduler`. The Python module (`import gpuqueue`) and the `gpuqueue` command are unchanged.
- Releases are built automatically: Python packages on the GitHub release, and the Docker image at
  `ghcr.io/mkamranr/gpuqueue`.

## 1.0.0rc1

A candidate for the first stable version. **Passed the acceptance scenario on a real NVIDIA RTX A6000** in the Docker image; see
[Acceptance](docs/acceptance.md).

- The Docker deployment publishes the API on port 47613 by default (`GPUQUEUE_HOST_PORT` to change it).
- New logo in the dashboard and README.
- Workers can run in Docker with `docker-compose.worker.yml`; the README explains how to add GPU servers.
- **[A compatibility promise](docs/compatibility.md)** for the REST API, SDK, command line, configuration, metrics, and plugins, checked by
  tests.
- **[Keys with roles](docs/security.md#keys-and-roles):** `monitor`, `viewer`, `submitter`, and `admin`, with an optional expiry. Keys can be
  replaced and revoked at once. Jobs record who submitted them, and `gpuqueue audit` shows who changed what.
- **[Monitoring](docs/observability.md):** `GET /metrics` for Prometheus, tested alert rules, and a Grafana dashboard. `/health` notices a
  scheduler that is stuck. Request IDs connect answers, the log, and the audit trail.
- **[Notifications](docs/plugins.md#notifications):** signed webhooks when jobs end, or for any other event. They survive restarts.
- **[Plugins](docs/plugins.md)** add notifiers and GPU backends.
- The dashboard, SDK, and command line support all of this.
- Requests larger than 4 MiB are refused.
- Fixed: an unexpected error in a GPU backend is now reported as a problem of that backend.

Nothing changes for existing jobs, settings, and keys. The existing key is now called the main key, and allows everything, as before.
The database is upgraded at the first start and cannot be used by 0.5 afterwards. Upgrade workers together with the daemon.

### Known limitations

- Jobs that run on the daemon's machine can read the main key there, so roles are no protection against their authors. See
  [how to avoid that](docs/security.md#keys-and-roles).
- One job cannot use several machines.
- There is one daemon, without a standby. While it is down, jobs on workers continue, but no new ones start.
- No GPU backend for other vendors exists yet.

## 0.5.0

Adds [workers](docs/workers.md): one queue for the GPUs of several machines. **Not yet validated on real NVIDIA hardware, or between
real machines**; see [Acceptance](docs/acceptance.md).

- **`gpuqueue worker`** adds a machine, lets it join with a token, and runs jobs on it. Workers connect to the daemon and need no
  open port.
- **`resources.worker`** (`--worker`) sends a job to one machine or to `any`.
- **Nothing runs twice, and no GPU is given away too early,** also if connections break or either side crashes. Jobs on workers
  carry on while the daemon is restarted.
- **Encrypted connections** are required between machines, and each worker has its own token, which can be revoked.
- `gpu.backend: none` is for a daemon that only manages workers.
- The dashboard, SDK, command line, and MCP server support all of this.
- Programs can report progress after the daemon was restarted, if they are still running.

Nothing changes for existing jobs and settings. The database is upgraded at the first start and cannot be used by 0.4 afterwards.

### Known limitations

- Programs and data are not copied to workers.
- A job on a worker that never comes back stays `RUNNING` until someone removes the worker by force.
- The daemon itself does not speak TLS, so workers need a reverse proxy, an SSH tunnel, or a VPN.
- There is one daemon. If it is down, running jobs on workers continue, but no new ones start.

## 0.4.0

Adds advanced scheduling. **Not yet validated on real NVIDIA hardware**; see [Acceptance](docs/acceptance.md).

- **Several GPUs per job** with `gpu_count` (`--gpus`). It gets all of them at once or waits. `vram_gb` is per GPU.
- **Groups and placement:** keep the jobs of a group together, spread them, or never let them share a GPU.
- **Quotas** for each group: jobs, GPUs, and memory held at the same time.
- **Policies:** `scheduler.policy` can keep GPUs free for a job that has waited long (`reserve`), or keep the order (`strict`).
- **Pausing:** hold back waiting jobs. Ask running ones that are `pausable` to save their work and exit, and resume them later.
- **Measured memory:** jobs show the most they used, and `--vram auto` reserves according to earlier runs.
- The dashboard, SDK, command line, and MCP server support all of this.

Nothing changes for existing jobs and settings. Good to know when upgrading:

- The database is upgraded at the first start and cannot be used by 0.3 afterwards. Make a copy first if you may want to go back.
- Jobs have two new statuses, `PAUSING` and `PAUSED`. SDK clients older than the daemon do not know them, so upgrade both.

### Known limitations

- Quotas rely on cooperation: everyone uses the same API key and can choose any group.
- Nothing is paused automatically, and a program must support pausing itself.
- How GPUs are connected is not considered when choosing several.
- In most containers, the memory of single jobs cannot be measured.

## 0.3.0

Adds [integrations](docs/integrations.md). **Not yet validated on real NVIDIA hardware**; see [Acceptance](docs/acceptance.md).

- Helpers for progress, and for keeping PyTorch within the declared memory.
- `gpuqueue comfyui` runs ComfyUI workflows as jobs.
- `gpuqueue with-server` runs a client against a model server such as vLLM or llama.cpp within one job.
- `gpuqueue mcp` lets AI agents see the queue and, if allowed, submit, cancel, and retry jobs.
- Examples for ComfyUI, Hugging Face, LTX-2, and model servers.
- Jobs get `GPUQUEUE_RESERVED_MEMORY_MB`. The SDK gets `queue()`.

## 0.2.0

Adds the dashboard. **Not yet validated on real NVIDIA hardware**; see [Acceptance](docs/acceptance.md).

- A web dashboard at the daemon's address: GPUs and waiting jobs drawn to one scale, live output, stopping and retrying jobs, and
  history. Turn it off with `server.dashboard_enabled`.
- New endpoints `GET /queue`, `GET /gpus/history`, and `GET /system/statistics`.

## 0.1.0rc1

First release candidate. **Not yet validated on real NVIDIA hardware**; see [Acceptance](docs/acceptance.md).

### Included

- A durable job queue in SQLite, with priorities, aging, and idempotent submission.
- Scheduling by declared GPU memory, measured GPU memory, and exclusivity, with an explanation for every job that waits.
- Supervised processes: timeouts, cancellation of the whole process group, retries with backoff, bounded logs, progress
  reports.
- Recovery after a crash of the daemon, including jobs that outlive it.
- REST API with key authentication, Python SDK, and command line.
- Installation with systemd or Docker.

### Known limitations

- One machine, NVIDIA GPUs, Linux. A job uses one GPU.
- Declared memory is a promise, not a limit. A job that uses more than it declared can still cause out-of-memory errors in
  others.
- Jobs are trusted. They run as the daemon's user, without isolation from each other, and can read the API key.
- Stopping the daemon stops its jobs. The exit code of a job that outlives a crash is lost, so it ends as `INTERRUPTED`.
- A process that starts its own session escapes supervision.
- There is one API key, and no TLS; use a reverse proxy.
- The SDK is synchronous only.
