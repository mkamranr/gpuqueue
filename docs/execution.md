# Running jobs

Each attempt runs as a process in its own session, watched by one thread of the daemon. Linux only. On a [worker](workers.md), the
same applies with the worker in the daemon's place.

> **Not a sandbox.** Jobs have all the permissions of the user that runs the daemon. Use a dedicated,
> non-root account, and only accept jobs from people you would let log in as that account.

## What a job sees

- **Command:** run directly, never through a shell. `$VAR`, `|`, and `;` have no special meaning.
- **Directory:** `working_dir`, or else the home directory of the daemon's user.
- **Input:** empty.
- **GPU:** `CUDA_VISIBLE_DEVICES` is set to the UUID of the assigned GPU. The job sees only that GPU, and
  sees it as **device 0** (`cuda:0`), whatever its real index. Several GPUs are separated by commas and become devices 0, 1, and so on.
  `GPUQUEUE_GPU_COUNT` says how many there are.
- **Identity:** `GPUQUEUE_JOB_ID` and `GPUQUEUE_ATTEMPT_ID`.
- **Memory:** `GPUQUEUE_RESERVED_MEMORY_MB` is what the job declared per GPU, if it did.
- **Progress:** `GPUQUEUE_PROGRESS_URL` and `GPUQUEUE_PROGRESS_TOKEN`, for
  [reporting progress](api.md#reporting-progress) and learning of a [request to pause](api.md#pausing), most easily with the
  [helpers](integrations.md#python-and-pytorch). The daemon's API key is never passed on.

Of the daemon's own environment, a job receives only `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `LC_*`,
`TZ`, `TMPDIR`, `LD_LIBRARY_PATH`, `CUDA_HOME`, and `CUDA_PATH`. Everything else is withheld because it may be secret.
Add names with `execution.inherited_environment`, for example `["HF_HOME"]`. The variables in the job's request
come on top. The `job.starting` event records the *names* that were set, never the values.

## Output

stdout and stderr are stored separately for each attempt. When a log reaches
`execution.max_log_size_mb`, the **oldest** half is dropped. Offsets count from the start of the stream, so they
stay valid. A full disk loses output but does not disturb the job.

Output is kept forever unless `execution.log_retention_days` is set. Then it is deleted that long after the attempt ended;
the job and its history remain.

Python buffers output when it is not writing to a terminal. Set `PYTHONUNBUFFERED=1` to see it immediately.

## How attempts end

| Ending | Status | `termination_reason` | Retried |
| --- | --- | --- | --- |
| Exit code 0 | `COMPLETED` | `exited` | |
| Exit code 75 after a [request to pause](scheduler.md#pausing) | `PAUSED` | `paused` | Runs again once resumed |
| Other exit code | `FAILED` | `exited` | Yes |
| Killed by a signal GPUQueue did not send | `FAILED` | `signalled` | Yes |
| Ran too long | `TIMED_OUT` | `timeout` | Yes |
| Could not be started | `FAILED` | `launch_failed` | No |
| Start could not be recorded | `FAILED` | `start_not_recorded` | Yes |
| Cancelled, **whatever the exit code** | `CANCELLED` | `cancelled` | No |
| Daemon shut down | `INTERRUPTED` | `daemon_shutdown` | Only with `execution.retry_interrupted` |
| Daemon crashed | `INTERRUPTED` | `daemon_lost` | Only with `execution.retry_interrupted` |
| Worker stopped, crashed, or removed by force | `INTERRUPTED` | `worker_shutdown`, `worker_lost`, `worker_removed` | Only with `execution.retry_interrupted` |

A negative exit code is the signal that ended the process.

## Retries

A job is retried up to `execution.retries` times. Until the next attempt is due, it is in `RETRY_WAIT` and holds no GPU;
`retry_at` says when that is. The delay starts at `execution.retry_backoff_seconds` and doubles with every attempt, up to
`execution.retry_backoff_max_seconds`. It survives a restart of the daemon.

Jobs interrupted by the daemon's own end are not retried by default, because running a job twice is not always harmless.
Set `execution.retry_interrupted` if it is for yours.

Any unsuccessful job can also be [retried by hand](api.md#retrying).

## Stopping a job

1. SIGTERM goes to every process in the job's session.
2. After the grace period, SIGKILL follows and is repeated every second.
3. Only when no process of the session is left does the job end and its GPU become available.

If a process cannot be killed, for example because it is stuck in a driver call, the job stays `CANCELLING`
(or `RUNNING`) and **keeps its GPU**. The daemon logs `process.termination_unconfirmed`.

Children that outlive the main process are stopped in the same way. The job keeps the main process's result.

A signal cannot hit an unrelated process: the main process is not reaped until the end, which stops the kernel from
reusing its number.

## When the daemon stops

**Shutdown** (SIGTERM or Ctrl+C) stops all jobs, because their output passes through the daemon.

**After a crash,** the next start examines each unfinished attempt, using the recorded process start time to rule
out a reused PID, and searching for its `GPUQUEUE_ATTEMPT_ID`:

- **No process left:** the job becomes `INTERRUPTED` and its GPU is released.
- **Processes survive:** the job keeps its status and its GPU, and the daemon logs `recovery.processes_survive` with the
  PIDs. It then checks every second and settles the job once they are gone. Cancelling the job or reaching its timeout
  stops them as usual.

Many programs do not survive for long, because their output has nowhere to go. A service manager may also stop them: the
[supplied systemd unit](installation.md#native) and containers do.

## Limitations

- For a job that survived a crash, further output, progress reports, and the exit code are lost, so it ends as
  `INTERRUPTED` even if it succeeded.
- If the main process of such a job is gone and a child has erased its environment, nothing proves that the child belongs to
  the job. It is not signalled, and the GPU stays reserved until it ends.
- A process that deliberately starts its own session (`setsid`) escapes supervision. It is not stopped and does not
  hold the GPU reservation.
