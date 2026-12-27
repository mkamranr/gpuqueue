# Python SDK

A thin, typed client for the [REST API](api.md). It never runs or schedules anything itself.

```python
from gpuqueue import GPUQueue

with GPUQueue() as queue:
    job = queue.submit(
        command=["python", "generate.py"],
        working_dir="/workspace/project",
        name="video-generation",
        vram_gb=12,
    )
    result = queue.wait(job.id, timeout=3600)
    print(result.status)
    print(queue.get_logs(job.id, tail=20).text)
```

`command` is a list, not a shell string. It and `working_dir` refer to the machine that runs the job: the daemon's, unless `worker` names
[another](workers.md) or is `"any"`.

Runnable examples are in [`examples/`](../examples).

## Connecting

| Argument | Default |
| --- | --- |
| `endpoint` | `$GPUQUEUE_ENDPOINT`, else `http://127.0.0.1:8765` |
| `api_key` | `$GPUQUEUE_API_KEY` |
| `connect_timeout`, `read_timeout` | 5 and 30 seconds |
| `read_retries` | 2 |

The daemon creates its key on first start:

```bash
export GPUQUEUE_API_KEY="$(cat ~/.local/share/gpuqueue/api_key)"
```

- Reuse one client, which threads may share, and close it with `close()` or a `with` block.
- For a daemon on another machine, use `https://` through a TLS proxy, or an SSH tunnel. With plain `http://`, the
  key can be read on the network.
- Proxy settings such as `HTTP_PROXY` are ignored for a daemon on this machine, so that the key stays on it.

## Methods

| Jobs | |
| --- | --- |
| `submit(command, ...)` | Returns a receipt with `id`, `status`, and `created_at` |
| `get_job(id)`, `list_jobs(...)` | Details of one job; a page of jobs, newest first |
| `wait(id, timeout=None, poll_interval=2)` | Polls until the job is over |
| `cancel(id)`, `retry(id)`, `pause(id)`, `resume(id)` | Return a receipt |
| `estimate_memory(name, group=None)` | What earlier jobs with this name used |
| `queue(limit=100)` | Which jobs hold a GPU, which wait, and why |
| `get_logs(id, ...)`, `get_events(id, ...)` | Output; history, including why a job is waiting |

| GPUs and system | |
| --- | --- |
| `list_gpus()`, `get_gpu(uuid)` | Telemetry and reservations |
| `enable_gpu(uuid)`, `disable_gpu(uuid)` | Allow or stop new jobs on a GPU |
| `list_workers()`, `get_worker(name)` | [Other machines](workers.md) that run jobs |
| `add_worker(name)`, `renew_worker_token(name)` | Return a `token`, shown only once |
| `enable_worker(name)`, `disable_worker(name)`, `remove_worker(name, force=False)` | Allow or stop new jobs on a worker; remove it |
| `identity()` | The name and role of the key in use |
| `list_keys()`, `add_key(name, role, expires_in_days=None)`, `renew_key(name)`, `remove_key(name)` | [Keys](security.md#keys-and-roles) for others. Adding and renewing return a `secret`, shown only once |
| `audit(actor=None, action=None, target=None)` | Who changed what |
| `health()`, `version()`, `system_info()`, `system_metrics()` | `health()` needs no key |

### More than one GPU, and more than one job

```python
estimate = queue.estimate_memory("train", group="research")
queue.submit(
    ["torchrun", "--nproc-per-node", "2", "train.py"],
    name="train",
    group="research",
    gpu_count=2,
    vram_gb=estimate.vram_gb or 20,  # Per GPU. None if too few runs were measured.
    placement="separate",
    pausable=True,
)
```

See [several GPUs](scheduler.md#several-gpus), [placement](scheduler.md#placement), [pausing](scheduler.md#pausing), and
[estimates](scheduler.md#memory-estimates).

### Waiting

`wait` returns the job **whether or not it succeeded**, so check `status`. After `timeout` seconds it raises
`WaitTimeoutError`, which is also a `TimeoutError`; the job keeps running. `submit(timeout_seconds=...)` is different: it
limits how long the job may run. A paused job is not over, so `wait` goes on.

### Following output

```python
offset = 0
while True:
    over = queue.get_job(job.id).status.is_terminal
    while (chunk := queue.get_logs(job.id, offset=offset)).text:
        print(chunk.text, end="", flush=True)
        offset = chunk.next_offset
    if over:
        break
    time.sleep(1)
```

## Errors

Import them from `gpuqueue.sdk`. All derive from `GPUQueueClientError`.

| Error | Meaning |
| --- | --- |
| `APIConnectionError` | The daemon could not be reached, or the connection broke |
| `APITimeoutError` | It did not answer in time (an `APIConnectionError`) |
| `InvalidRequestError` | The request is invalid or against server policy |
| `AuthenticationError`, `PermissionDeniedError`, `NotFoundError`, `ConflictError`, `ServerError` | 401, 403, 404, 409, 5xx |
| `InvalidResponseError` | The answer did not come from a compatible daemon |
| `WaitTimeoutError` | `wait` ran out of time |

The errors for HTTP statuses derive from `APIError` and have `status_code`, `code`, `message`, and `details`.
Impossible arguments, such as a string as `command`, raise `TypeError` or `ValueError`.

### Repeated requests

Requests that only read are repeated automatically if the connection fails or the answer is 502, 503, or 504. Requests that
change something **never** are, because they may have taken effect. To repeat a submission safely, give it an
`idempotency_key`:

```python
key = str(uuid.uuid4())
for _ in range(3):
    try:
        job = queue.submit(["python", "train.py"], vram_gb=8, idempotency_key=key)
        break
    except APIConnectionError:
        time.sleep(5)
```
