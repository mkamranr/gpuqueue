# Scheduler

`Scheduler.schedule_once()` considers every `QUEUED` and `WAITING` job once:

1. Order the queue.
2. For each job, check its [quota](#quotas), and ask `ResourceManager` for GPUs.
3. If there are enough, take the write lock, **decide again** on current data, and commit the attempt, the
   reservations, and the `SCHEDULED` status together.
4. After the commit, hand the attempt to the [executor](execution.md).

What happens to the jobs behind one that does not fit depends on the [policy](#policies).

## Order

```text
effective priority = base + min(floor(waited / aging_interval_seconds), max_aging_bonus)
```

The base is `low` 0, `normal` 1, `high` 2, `critical` 3. Ties go to the oldest job, then the lowest ID.
Waiting time counts from submission, so a retried job keeps its age.
Aging moves in whole levels so that an aged job *ties* with newcomers and wins by being older.

## Policies

A steady flow of small jobs can keep a large one waiting for ever, because there is always one that fits into what the last one
left. `scheduler.policy` decides about this:

| Policy | A job that does not fit | Good for |
| --- | --- | --- |
| `backfill` (default) | is passed over. Nothing is kept free for it | Using the GPUs as much as possible |
| `reserve` | is passed over at first. After `scheduler.reserve_after_seconds` (10 minutes), nothing new starts on the GPUs it needs until it has them. One job at a time is helped like this | Mixed sizes |
| `strict` | holds up every job behind it, even those that would fit elsewhere | Keeping the order, whatever the cost |

- Only jobs behind it are held back. Jobs of higher effective priority still go first, so with `reserve`, urgent jobs can
  delay it further.
- A job holds up nobody if the end of GPUQueue's own jobs would not help it: because it is too large, reached its quota, may only
  use a GPU that is missing or turned off, or because other programs use the memory.
- `reserve` chooses the GPUs with the least reserved memory and stays with them. It does not know how long the jobs on them will
  run. After a restart of the daemon, it chooses again.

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

## Several GPUs

A job with `gpu_count` gets that many different GPUs at the same moment, or waits. It never holds some while waiting for the rest.
`vram_gb` is what it needs **on each**, and each must pass the checks above. `exclusive` applies to all of them.

GPUQueue does not know how GPUs are connected. If that matters, name suitable ones with `gpu`.

## Placement

`group` is a label for jobs that belong together. With it, a job can say where it wants to be, seen from the GPUs that running
jobs of its group use:

| `placement` | Meaning |
| --- | --- |
| `any` (default) | No matter |
| `pack` | Prefer the same GPUs |
| `spread` | Prefer GPUs with as few of them as possible |
| `separate` | Never the same GPU. Wait instead |

Each job's placement applies to its own start only. If no two jobs of a group may meet, give all of them `separate`.

## Quotas

Quotas limit what the jobs of a group may hold **at the same time**:

```yaml
scheduler:
  quotas:
    research: {max_gpus: 2, max_vram_gb: 40}
    nightly: {max_jobs: 1}
    "*": {max_jobs: 4}
```

- `"*"` applies to each group that is not listed, counted separately, and to all jobs without a group, counted together.
- `max_gpus` counts per job: two jobs that share a GPU count as two. `max_vram_gb` is the sum of what was declared on all GPUs, and
  makes `vram_gb` necessary.
- A job that could never start under its quota is refused when it is submitted.
- Without quotas for a group, it has no limit.

This helps people who cooperate. It is **not a protection**: everyone uses the same API key and can choose any group.

## Pausing

`POST /jobs/{id}/pause`, `gpuqueue jobs pause`, and the dashboard's Pause button do one of two things:

- **A waiting job** is held back until it is resumed. This works for every job.
- **A running job** is *asked* to save its work and exit. It must have been submitted with `pausable`, which promises that its
  program [looks for the request](integrations.md#pausing). Meanwhile it is `PAUSING` and keeps its GPU.

A paused job holds nothing. Once resumed, it queues with its old age, and **the same command runs again**, possibly on another
GPU; continuing from the saved work is up to the program. A pause does not use up a retry. The time limit starts anew.

Nothing is ever frozen or forced: GPU memory cannot be taken from a running program, so a program that ignores the request simply
runs on. Resuming a `PAUSING` job withdraws the request.

## Memory estimates

GPUQueue records the most memory that each attempt was seen using. `gpuqueue submit --vram auto --name NAME` uses this: from the
last 20 completed jobs with the same name and group, it takes the highest and adds a tenth, or at least 256 MB. It needs at least 3
of them, and does not guess otherwise. The figure is per GPU.

This is a summary of the past, **not a prediction** from what the job does. Use one name for work of one size.

- Peaks between two samples (`gpu.telemetry_interval_seconds`) are missed.
- The driver must report memory per process, and its process IDs must mean something to the daemon. In a container this usually needs
  the host's PID namespace (`--pid=host`); without it, nothing is recorded.

## Choosing between GPUs

Placement, then fewest reservations, then tightest fit, then lowest utilization (unknown counts as fully busy), then lowest
index. A list in `resources.gpu` means "choose from these". With `resources.worker` set to `any`, the GPUs of all
[machines](workers.md) that are online and enabled are compared in the same way.

## Why is my job waiting?

Look at `GET /jobs/{id}/events`. The `job.waiting` event holds the reason. If it changes, a `scheduler.no_eligible_gpu` event is
added. `scheduler.job_bypassed` records the first time a job behind it was started instead, and
`scheduler.gpus_kept_free` that GPUs are now [kept free](#policies) for it.

| Reason | Meaning |
| --- | --- |
| `TELEMETRY_UNAVAILABLE`, `TELEMETRY_STALE` | No recent GPU readings |
| `GPU_BACKEND_UNAVAILABLE` | The driver is not working |
| `UNBOUNDED_JOBS_DISABLED` | VRAM is undeclared and the server no longer allows that |
| `NO_ELIGIBLE_GPU` | Each GPU was rejected with one of the codes below |
| `NOT_ENOUGH_GPUS` | The same, for a job that needs several: `gpus_suitable` of `gpus_needed` would do |
| `WORKER_UNAVAILABLE` | The [worker](workers.md) it must run on is not connected, or was removed |
| `WORKER_DISABLED` | That worker was switched off for new jobs |
| `QUOTA_EXCEEDED` | Its group has `in_use` of `allowed` and the job adds `needed`. `limit` names the quota; memory is in MB |
| `BEHIND_ANOTHER_JOB` | Policy `strict`: a job before it is waiting |

If a job may run on `any` machine, `machines` lists those that could not be considered at all, and why.

| GPU code | Meaning |
| --- | --- |
| `NOT_DETECTED`, `DISABLED`, `UNREADABLE` | The GPU cannot be used at the moment |
| `EXCLUSIVELY_RESERVED`, `IN_USE` | Sharing rules |
| `INSUFFICIENT_MEMORY` | Not enough memory now |
| `EXCEEDS_CAPACITY` | Would not fit even if the GPU were idle |
| `SAME_GROUP` | Placement `separate`, and a job of its group is there |
| `KEPT_FREE` | Policy `reserve`: the GPU is meant for a job that has waited longer |

## Failures

- **Dispatch refused** (`DispatchError`, no process exists): the job becomes `FAILED`, or `CANCELLED` if
  cancellation was requested, and the reservation is released.
- **Dispatch crashed** (any other exception, a process might exist): the job stays `SCHEDULED` and keeps its
  reservation until recovery can establish the truth.
- **One faulty job** is logged and skipped. **A failed cycle** is logged and retried.

## Limitations

- With the default policy, a steady flow of small jobs can keep a large one waiting indefinitely.
- Nothing is paused or stopped automatically to make room for a more important job.
- All GPUs of a job are on one machine. How they are connected is not considered.
