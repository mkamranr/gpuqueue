# Plugins

A plugin is a Python package installed next to GPUQueue. It can add:

| | Used for | Selected with |
| --- | --- | --- |
| A **notifier** | Telling another system what happens to jobs | `notifications.NAME.type` |
| A **GPU backend** | GPUs that are not read through NVIDIA's driver | `gpu.backend` |

**A plugin runs inside the daemon, with all its permissions.** Install only what you trust. Being installed is not enough to be
used: a plugin's code is loaded only if the configuration names it.

```bash
gpuqueue plugin list
```

GPUQueue contains one notifier, `webhook`, and the backends `nvidia` and `none`. No other backend exists yet, and none has been tried
with real hardware of another vendor.

## Notifications

```yaml
notifications:
  team:                             # Any name
    type: webhook
    events: [job.completed, job.failed]
    options:
      url: https://hooks.example.com/gpuqueue
      secret_file: ~/.config/gpuqueue/webhook-secret
```

| Key | Default | Meaning |
| --- | --- | --- |
| `type` | required | `webhook`, or what a plugin provides |
| `events` | how jobs end | Any [kinds of event](api.md#events), such as `job.running` |
| `max_age_hours` | `24` | Events that could not be delivered for this long are given up |
| `options` | | Depend on the type |

Restart the daemon after a change. Try it out with:

```bash
gpuqueue plugin test-notifier team
```

- Events are delivered **in order and at least once**. After a crash the last one can arrive again, with the same `id`.
- If delivery fails, it is tried again after 2 seconds, then ever less often, up to every 5 minutes. Later events wait meanwhile.
- What happens while the daemon is down for a moment, or the receiver is, is delivered afterwards.
- Jobs never wait for notifications.
- A new notifier starts with what happens from then on. The position is kept by name, so renaming one starts again.

### Webhook

| Option | Default | Meaning |
| --- | --- | --- |
| `url` | | Where to send events |
| `url_file` | | A file with the address, instead of `url`, if the address itself is secret |
| `secret_file` | none | A file with a secret to sign requests with |
| `timeout_seconds` | `10` | How long to wait for an answer |

Each event is a `POST` with JSON:

```json
{
  "id": "0a4c…",
  "event": "job.failed",
  "created_at": "2026-12-27T10:15:00+00:00",
  "summary": "GPUQueue job 'train' (5f1e…): failed. The process exited with code 1.",
  "job": {"id": "5f1e…", "name": "train", "status": "FAILED", "group": null, "submitted_by": "alice"},
  "attempt": 1,
  "error_message": "The process exited with code 1.",
  "details": {}
}
```

`details` is what the job's event contains. `job.status` is the present one: `RETRY_WAIT` after a failure means that the job will be
tried again. Commands, output, and variables are not sent.

Answer with any 2xx status. For `408`, `425`, `429`, and 5xx, or no answer, the event is sent again. Any other status means that it is
not wanted, and it is dropped. Redirects are not followed.

With a secret, check that a request comes from your daemon and is recent:

```python
import hashlib, hmac, time


def is_genuine(secret: bytes, headers, body: bytes) -> bool:
    timestamp = headers["X-GPUQueue-Timestamp"]
    expected = hmac.new(secret, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return (
        hmac.compare_digest(headers["X-GPUQueue-Signature"], f"sha256={expected}")
        and abs(time.time() - int(timestamp)) < 300
    )
```

Chat services expect a format of their own. Put a small service in between, or write a notifier.

## Writing a notifier

[`examples/plugin`](../examples/plugin) is a complete package that appends events to a file. To try it, install it into the environment
that GPUQueue is installed in:

```bash
/opt/gpuqueue/bin/pip install ./examples/plugin
```

```yaml
notifications:
  log: {type: jsonlines, options: {path: ~/events.jsonl}}
```

The package names its class in `pyproject.toml`:

```toml
[project.entry-points."gpuqueue.notifiers"]
jsonlines = "gpuqueue_jsonlines:JsonLinesNotifier"
```

- The class is called with `options`, a mapping. If they are wrong, raise `ValueError`; the daemon then says so and does not start.
- `notify(notification)` delivers one event, within some seconds. If it raises, the event is tried again later. Raise
  `UndeliverableError` if that would be pointless.
- `close()` is called when the daemon stops.
- Everything runs on a thread of its own, so a slow notifier delays nothing else.
- Exceptions end up in the log, so keep secrets out of their messages.

## Writing a GPU backend

```toml
[project.entry-points."gpuqueue.hardware"]
mygpu = "my_package:MyBackend"
```

```yaml
gpu:
  backend: mygpu
  options: {}
```

The class is called with `options` and has the methods of `HardwareProvider`:

| Method | |
| --- | --- |
| `discover()` | Returns a `DiscoveryResult` with a `DiscoveredGPU` for each. Raises `HardwareUnavailableError` if nothing can be read |
| `get_metrics(uuid)` | Returns the `GPUMetrics` of one. Raises `HardwareError` if it cannot be read |
| `job_environment(uuids)` | Returns the variables that make a program use these GPUs, like `CUDA_VISIBLE_DEVICES`. If it raises, the job fails |
| `close()` | Releases everything. Can be called repeatedly |

```python
from gpuqueue.plugins import DiscoveredGPU, DiscoveryResult, GPUMetrics


class MyBackend:
    def __init__(self, options):
        pass

    def discover(self):
        return DiscoveryResult(
            (DiscoveredGPU("GPU-0a1b", 0, "My GPU", total_memory_mb=16384),), driver_version="1.0"
        )

    def get_metrics(self, device_uuid):
        return GPUMetrics(used_memory_mb=512, free_memory_mb=15872)

    def job_environment(self, gpu_uuids):
        return {"MY_VISIBLE_DEVICES": ",".join(gpu_uuids)}

    def close(self):
        pass
```

- **Never guess.** Leave out what the device does not report. An invented value can make the scheduler start a job that does not fit.
- Round free memory down and used memory up.
- A UUID is `GPU-` and up to 92 letters, digits, and hyphens. It must stay the same across restarts, because GPUs are remembered by it.
- `discover` and `get_metrics` are called every few seconds, always from the same thread. `job_environment` is called from others.
- After a failure, a later `discover` must work again once the cause is gone.
- Without `GPUMetrics.process_memory_mb`, GPUQueue cannot measure how much memory each job uses.
- [Workers](workers.md) use the backend in their own configuration, so different machines can have different ones.

See what GPUQueue gets from it, without starting the daemon:

```bash
gpuqueue plugin test-gpu
```

`gpuqueue.plugins` has everything that a plugin may import, and is covered by the [compatibility promise](compatibility.md).
