# Changelog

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
