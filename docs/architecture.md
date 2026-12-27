# Architecture

GPUQueue is a modular monolith: one daemon, one database, clear internal boundaries.

| Package | Responsibility |
| --- | --- |
| `domain` | Types, validation, and state machines. No I/O |
| `database` | SQLite engine, migrations, repositories |
| `core` | Submission policy, lifecycle, admission, and [scheduling](scheduler.md). Knows nothing about HTTP |
| `api` | HTTP: schemas, routes, error format |
| `cli` | The [`gpuqueue` command](cli.md). Uses the SDK for everything but `serve` and `config show` |
| `hardware` | Provider interface, NVIDIA provider, recording devices |
| `telemetry` | Background sampling and snapshots |
| `execution` | [Processes](execution.md): launch, supervision, logs, recovery |
| `dashboard` | The built [dashboard](dashboard.md). Its source is in `frontend/`, and it uses only the REST API |
| `workers` | [Other machines](workers.md): the daemon's side, the worker's side, and what they say to each other |
| `metrics` | In-memory measurements since the daemon started |
| `integrations` | [Helpers and runners](integrations.md) for use inside jobs, and the MCP server. The daemon does not use them |
| `daemon` | Assembles everything and controls start and stop order |
| `sdk` | [Python client](sdk.md). Uses only the REST API and imports nothing else from GPUQueue |

## Persistence

All access goes through a unit of work:

```python
with database.write() as uow:
    job = JobLifecycle(uow, now=now).submit(spec)
```

- It commits on success and rolls back on any exception.
- `write()` uses `BEGIN IMMEDIATE`, so a read-check-write sequence cannot act on stale data.
  `read()` is a snapshot that SQLite itself prevents from writing.
- Never launch or wait for a process inside a unit of work.
- Repositories return immutable domain records, never ORM rows.
- Status changes state the expected current status. A mismatch raises `StaleStateError`.

Database constraints back up the application checks: one attempt in progress per job, one held
reservation per attempt and GPU, and one held exclusive reservation per GPU. Exclusive *versus shared* claims
on a GPU cannot be expressed as an index, so `ReservationRepository.create_pending` checks them under
the write lock.

The database cannot know whether a process has exited. Releasing a reservation only after its process
group is confirmed gone is the obligation of whoever moves a job to a terminal status.

## Job lifecycle

`JobLifecycle` is the only code that changes a status. Each operation updates the job, its attempt,
its reservation, and the event log in one transaction. Every transition writes exactly one event whose payload
holds `from` and `to`; reserving and releasing a GPU write their own.

- `schedule()` creates the attempt and reserves its GPUs, all or none. From then until the job ends, job and attempt share a status.
- The reservation is `PENDING` until the job runs, `ACTIVE` while it runs or is asked to pause, `RELEASING` while it is cancelled.
- A terminal status, or `PAUSED`, releases the reservation, so it asserts that the process group is confirmed gone.
- `request_cancellation()` goes straight to `CANCELLED` only when no attempt is in progress. Otherwise it
  records `CANCELLING`. If that happens before launch, the launch's own transition to `STARTING` then fails,
  so a cancelled job cannot start.

- A paused attempt is over. Resuming the job leads to a new attempt.

`JobManager` applies server policy and defaults before a job is stored.

`QueuePass` in `core/queue_rules.py` holds the rules that depend on other jobs, which are quotas and policies. The scheduler and
`GET /queue` both use it, so that what people are told is what happens. `ResourceManager` judges GPUs, each on its own.

## Workers

The scheduler does not know where a job runs. It sees GPUs that belong to machines, and hands each scheduled attempt to a dispatcher.
`FleetDispatcher` passes it to the local `ProcessExecutor` or to `WorkerHub`.

- `WorkerHub` is the daemon's side. Workers only talk to its `sync()` and `append_log()`. It decides nothing about processes: an
  attempt that may have started is over only when the worker says so, or when an operator removes the worker by force.
- `WorkerAgent` is the worker's side. It has a database of its own and uses the same executor, recovery, log store, and telemetry as
  the daemon, with the same job and attempt IDs. There is no scheduler and no API.
- `sync` carries the full state in both directions and has the same effect if it is repeated. A session and a sequence number keep
  delayed calls and second processes from changing anything.
- Times are sent as "so many seconds ago", so the clocks of the machines need not agree.
- `JobLifecycle.withdraw()` puts a job back into the queue that was assigned but certainly not started.

## Hardware and telemetry

`TelemetryCollector` runs on its own thread. Each cycle discovers devices, reads them, records changes
in `gpu_devices`, and publishes one immutable `HardwareSnapshot`. Readers call `state()`, which never
blocks and also says whether the snapshot is fresh.

- **Unknown is never zero.** A reading the device does not support is `None`. A device that cannot be
  read has `metrics=None` and an error. If the backend is down, the snapshot has no devices at all.
- **Stale means unknown.** Age counts from the start of a cycle. If a driver call hangs, no snapshot is
  published and the last one goes stale. Admission must not rely on a stale snapshot.
- **Recovery is automatic.** NVML fixes its view of the hardware at initialisation. A failed backend is
  reinitialised on the next cycle, and a session with a broken GPU at most every 30 seconds. A GPU
  added while every other GPU is healthy is only noticed after a restart.
- **Memory rounds against admission:** free memory down, used memory up.
- **Memory use of jobs** is recorded by `UsageRecorder` after a snapshot is published. It matches the driver's processes to
  attempts by their environment, and its failures cannot disturb telemetry.
- **Devices are never deleted**, because job history refers to them.
- **`FakeHardwareProvider` cannot be selected by configuration**, so a daemon cannot report invented
  hardware.

A backend can be a [plugin](plugins.md). `extensions.py` finds plugins by their entry points, and loads one only if the configuration names it.

GPU problems appear under `components.gpu_backend` in the health response and never change the
daemon's own status.

## Access

`api/auth.py` turns a key into a `Principal`, and each route says which role it needs. Whether somebody may change a job is decided in
one place, `Principal.may_change_job_of`. Routes that change something write to the audit trail **after** it has happened, in a transaction
of its own, so a crash in between can lose the entry but never the change.

## Notifications

Each notifier has a `NotificationSender` with its own thread. It reads the append-only events from the database and remembers the last one
it passed on. Nothing in the scheduler knows about notifiers, so they cannot delay it, and events survive a restart.

## Compatibility

`scripts/contract.py` describes what users see, and compares it with what was recorded. See [Compatibility](compatibility.md).

## Differences from the specification

**Transitions for workers.** `SCHEDULED` → `QUEUED` was added, for an offer taken back from a silent worker.

**Hardware interface.** Section 10.1 sketches `discover_devices() -> list[GPUDevice]`. `discover()`
returns a `DiscoveryResult` instead, so that a GPU which exists but cannot be identified is reported
rather than silently missing. MIG partitions are not listed; the parent GPU is.

**State transitions.** Section 9.2 omits some transitions that other sections need:

| Added | Reason |
| --- | --- |
| `SCHEDULED`, `STARTING`, `RUNNING`, `CANCELLING` → `INTERRUPTED` | Section 20.1 requires recovery to mark lost attempts, but nothing could reach the state |
| `SCHEDULED` → `FAILED` | A failed dispatch is a failure, so that normal retry rules apply |
| `SCHEDULED`, `STARTING` → `CANCELLING` | Otherwise a cancel request during launch would be refused |
| `WAITING`, `RETRY_WAIT` → `CANCELLED` | Section 9.2 allows cancelling a queued job; these are also waiting with no process |
| `PAUSING` and `PAUSED`, and the transitions to and from them | Cooperative pausing, a goal for 0.4 without details |

A process that exits successfully while `CANCELLING` becomes `CANCELLED`, and the attempt keeps its exit code.
`JobLifecycle.conclude()` decides this, and also whether a job is retried.

**Authentication** was moved from phase 6 to phase 5, so that no version runs commands for unauthenticated callers.

**Events.** `job.starting` and `job.cancelled` were added so that every transition has an event, and
`scheduler.job_bypassed` for section 12.6.

**Admission.** Section 11.3 only defines the measured limit. The promised limit was added because section 7.5
says reservations must prevent over-admission by *declared* requirements.

**Progress credentials** are an HMAC of the attempt ID with a secret in the daemon's database. Nothing needs to be stored or
cleaned up for each attempt, and jobs on workers can still report after the daemon was restarted.

**Schema.** Columns were added: `jobs.progress_updated_at`, which section 9.3 requires;
`jobs.idempotency_key` and `jobs.request_fingerprint`, for section 15.5;
`resource_reservations.activated_at`, which tells whether telemetry can already see a process; and
`job_events.sequence`, because events sharing a timestamp would otherwise have no defined order.
`job_logs.file_path` is relative to the log directory, so a stored path cannot escape it.

**Configuration.** `database.busy_timeout_ms`, `gpu.unbounded_min_free_gb` (section 11.5),
`execution.inherited_environment`, `security.api_key_file`, and the `logging` section were added.
