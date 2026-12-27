# Changelog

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
