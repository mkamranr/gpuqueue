# Scheduler

`Scheduler.schedule_once()` considers every `QUEUED` and `WAITING` job once:

1. Order the queue.
2. For each job, ask `ResourceManager` for a GPU.
3. If there is one, take the write lock, **decide again** on current data, and commit the attempt, the
   reservation, and the `SCHEDULED` status together.
4. After the commit, hand the attempt to the [executor](execution.md).

A job that does not fit is passed over, so it cannot block smaller jobs behind it.

## Order

```text
effective priority = base + min(floor(waited / aging_interval_seconds), max_aging_bonus)
```

The base is `low` 0, `normal` 1, `high` 2, `critical` 3. Ties go to the oldest job, then the lowest ID.
Waiting time counts from submission, so a retried job keeps its age.
Aging moves in whole levels so that an aged job *ties* with newcomers and wins by being older.

## Memory admission

A job fits if its declared VRAM is at most the lower of two limits:

| Limit | Formula | Protects against |
| --- | --- | --- |
| Measured | free memory − unrealized reservations − margin | Memory used by anyone, including programs GPUQueue does not manage |
| Promised | total memory − all held reservations − margin | A running job that has not yet allocated what it declared |

A reservation is **unrealized** until its process is confirmed running *and* telemetry has been sampled
since. After that its memory shows up as used, so the measured limit stops subtracting it. The promised
limit uses no measurement, so nothing is counted twice.

The consequence: a job reserves what it declares for as long as it runs, even if it uses less.
Over-declaring wastes capacity.

This is **best-effort**. GPUQueue cannot stop a process from exceeding its declaration, or an unmanaged
program from taking memory after admission. In particular, if unmanaged programs use a lot of memory, a
second job can be admitted before a first one has finished allocating.

Nothing is admitted if telemetry is missing or stale, or if a GPU's free memory is unknown.

### Sharing

- An exclusive job needs a GPU with no reservations, and keeps others off until it ends.
- A job without `vram_gb` is only considered with `gpu.allow_unbounded_jobs`. It is treated as exclusive and
  needs `gpu.unbounded_min_free_gb` free, plus the margin.
- Neither affects programs that GPUQueue does not manage.

## Choosing between GPUs

Fewest reservations, then tightest fit, then lowest utilization (unknown counts as fully busy), then lowest
index. A list in `resources.gpu` means "one of these", never "all of these".

## Why is my job waiting?

Look at `GET /jobs/{id}/events`. The `job.waiting` event holds the reason. If it changes, a `scheduler.no_eligible_gpu` event is
added. `scheduler.job_bypassed` records the first time a job behind it was started instead.

| Reason | Meaning |
| --- | --- |
| `TELEMETRY_UNAVAILABLE`, `TELEMETRY_STALE` | No recent GPU readings |
| `GPU_BACKEND_UNAVAILABLE` | The driver is not working |
| `UNBOUNDED_JOBS_DISABLED` | VRAM is undeclared and the server no longer allows that |
| `NO_ELIGIBLE_GPU` | Each GPU was rejected with one of the codes below |

| GPU code | Meaning |
| --- | --- |
| `NOT_DETECTED`, `DISABLED`, `UNREADABLE` | The GPU cannot be used at the moment |
| `EXCLUSIVELY_RESERVED`, `IN_USE` | Sharing rules |
| `INSUFFICIENT_MEMORY` | Not enough memory now |
| `EXCEEDS_CAPACITY` | Would not fit even if the GPU were idle |

## Failures

- **Dispatch refused** (`DispatchError`, no process exists): the job becomes `FAILED`, or `CANCELLED` if
  cancellation was requested, and the reservation is released.
- **Dispatch crashed** (any other exception, a process might exist): the job stays `SCHEDULED` and keeps its
  reservation until recovery can establish the truth.
- **One faulty job** is logged and skipped. **A failed cycle** is logged and retried.

## Limitations

- A steady flow of small jobs can keep a large job waiting indefinitely. Aging puts the large job first in
  line, but memory is not saved up for it.
- No preemption, and one GPU per job.
