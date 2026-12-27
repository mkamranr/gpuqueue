# REST API

Base URL: `http://127.0.0.1:8765/api/v1`. The daemon serves its own reference at `/api/v1/docs` and the
OpenAPI document at `/api/v1/openapi.json`.

## Authentication

Every endpoint except `/health` and the reference needs an API key. The exceptions are
[progress reporting](#reporting-progress) and what workers use, which have their own tokens.

```bash
export GPUQUEUE_KEY="$(cat ~/.local/share/gpuqueue/api_key)"
curl -H "Authorization: Bearer $GPUQUEUE_KEY" http://127.0.0.1:8765/api/v1/jobs
```

`gpuqueue serve` generates this main key on first start. Make [more keys](security.md#keys-and-roles) that allow less. **A key that can
submit jobs allows running any command as the daemon's user.** The daemon speaks plain HTTP, so use
a TLS proxy or an SSH tunnel to reach it from another machine.

## Compatibility

Everything here stays compatible until a version 2 of GPUQueue; see [the promise](compatibility.md). New fields can appear in answers at any
time, so ignore those you do not know.

## Endpoints

| Endpoint | Purpose |
| --- | --- |
| `POST /jobs` | Submit a job |
| `GET /jobs` | List jobs, newest first |
| `GET /jobs/{id}` | Job with its latest attempt |
| `GET /jobs/{id}/logs` | Captured output |
| `GET /jobs/{id}/events` | What happened to the job, and why it is waiting |
| `POST /jobs/{id}/cancel` | Cancel, or request cancellation |
| `POST /jobs/{id}/retry` | Run an unsuccessful job again |
| `POST /jobs/{id}/pause`, `…/resume` | Hold a job back, or ask it to save its work and exit; queue it again |
| `POST /jobs/{id}/progress` | Report progress from inside the job |
| `GET /jobs/{id}/progress` | Ask, from inside the job, whether it should pause |
| `GET /estimates/memory` | What jobs with a certain name used |
| `GET /gpus`, `GET /gpus/{uuid}` | GPUs, their telemetry, and reservations |
| `POST /gpus/{uuid}/enable`, `…/disable` | Allow or stop new jobs on a GPU |
| `GET /gpus/history` | Up to an hour of telemetry |
| `GET /queue` | Which jobs hold a GPU, and which wait, in what order, and why |
| `GET /workers`, `POST /workers` | [Other machines](#workers); add one |
| `GET /workers/{name}`, `DELETE /workers/{name}` | One of them; remove it |
| `POST /workers/{name}/enable`, `…/disable`, `…/token` | Allow or stop new jobs; replace its token |
| `GET /identity` | The name and role of the key in use |
| `GET /keys`, `POST /keys` | [Keys](#keys); add one |
| `POST /keys/{name}/renew`, `DELETE /keys/{name}` | Replace a key; remove it |
| `GET /audit` | Who changed what |
| `GET /health` | [Health](observability.md#health) of the daemon, database, scheduler, and GPU backend |
| `GET /version` | Daemon and API version |
| `GET /system/info` | Machine, driver, uptime, and the limits applied to jobs |
| `GET /system/metrics` | Totals and measurements |
| `GET /system/statistics` | How jobs ended, waited, and ran in the past |
| `GET /metrics`, **without** `/api/v1` | Measurements for [Prometheus](observability.md#prometheus) |

## Submitting

```bash
curl -X POST http://127.0.0.1:8765/api/v1/jobs \
  -H "Authorization: Bearer $GPUQUEUE_KEY" -H 'Content-Type: application/json' \
  -d '{"command": ["python", "generate.py"], "working_dir": "/workspace", "resources": {"vram_gb": 12}}'
```

Only `command` is always required. It is an argument list, never a shell string. `resources.vram_gb` is
required unless the server sets `gpu.allow_unbounded_jobs`.

- `resources.gpu` is `"auto"`, an index, a UUID, or a list meaning "choose from these".
- `resources.gpu_count` is how many GPUs it uses at once, 1 by default. `vram_gb` is **per GPU**.
- `resources.worker` is a [worker](workers.md)'s name, `any`, or `local`. The command and directory refer to that machine.
- `group` is a label of letters, digits, `.`, `_`, and `-`, for [quotas](scheduler.md#quotas) and
  [`resources.placement`](scheduler.md#placement).
- `execution.pausable` promises that the program [can pause](#pausing).
- `priority` is `low`, `normal`, `high`, or `critical`.
- `working_dir` must be an absolute path to a directory the daemon can access. For another machine, this is only found out there.
- `execution.retries` may not exceed the server's `execution.max_retries`.
- The server's default timeout and grace period are recorded on the job when it is submitted.
- `CUDA_VISIBLE_DEVICES` and `GPUQUEUE_*` variables are managed by GPUQueue and are rejected.

Limits: whole request 4 MiB, name 200 characters, group 64 characters, command 128 KiB, environment 64 KiB, metadata 16 KiB.

Responses list the *names* of environment variables, never their values. The command and metadata are
returned as submitted, so do not put credentials in them.

### Repeating a request safely

If a submission times out, you cannot tell whether it arrived. Send an `Idempotency-Key` header with a value unique to
the job, such as a UUID, and simply repeat the request: the job is only created once, and every response describes that job.
Keys never expire. Sending a key again with a *different* job returns `409 IDEMPOTENCY_KEY_REUSED`.

## Listing

Filters: `status` (repeatable), `priority`, `group`, `created_after`, `created_before`. Times need a UTC offset and
are exclusive. Pages: `limit` (1–500, default 50) and `offset`.

## Logs

`GET /jobs/{id}/logs` works while the job is running. Parameters:

- `stream`: `stdout` (default) or `stderr`.
- `attempt`: attempt number; defaults to the latest.
- `tail`: return the last lines (up to 10,000), within `limit`.
- `offset`, `limit`: a range in bytes. `limit` defaults to 64 KiB and is at most 1 MiB.

To follow a job, keep passing `next_offset` from the response as `offset`. If the returned `offset` is later than the one you
asked for, the output between them has been [dropped](execution.md#output).

## Cancelling

Cancellation is asynchronous. A job that was never scheduled becomes `CANCELLED` immediately. Any other
unfinished job becomes `CANCELLING`, which means its process may still be running; it becomes `CANCELLED`
once termination is confirmed. Repeating the request is harmless. A finished job returns `409`.

## Pausing

`POST /jobs/{id}/pause` makes a waiting job `PAUSED` at once. A running one becomes `PAUSING`: it was asked to save its work and exit.
If it was not submitted as `pausable`, the answer is `409`. `POST /jobs/{id}/resume` queues a paused job again, or withdraws the
request. See [what pausing means](scheduler.md#pausing).

A program learns of the request with `GET $GPUQUEUE_PROGRESS_URL` and the token described under
[reporting progress](#reporting-progress). The answer is `{"pause_requested": true}` or `false`. To follow it, save and **exit with
code 75**. Any other code ends the job as usual. Python programs can use the [helpers](integrations.md#pausing).

## Retrying

`POST /jobs/{id}/retry` queues a `FAILED`, `TIMED_OUT`, or `INTERRUPTED` job for one more attempt, regardless of its
`execution.retries`. It keeps its ID, and earlier attempts keep their logs. A job in `RETRY_WAIT` is queued at once instead
of at its `retry_at`. Any other state returns `409`.

## Events

`GET /jobs/{id}/events` lists events, oldest first, with `limit` and `offset` as for jobs. To follow a job, pass the
number of events received so far as `offset`. See [why a job is waiting](scheduler.md#why-is-my-job-waiting).

## Reporting progress

A running job finds two variables in its environment. This needs only the standard library (a complete example is in
`examples/progress_reporting`):

```python
import json, os, urllib.request


def report(percent, message):
    urllib.request.urlopen(
        urllib.request.Request(
            os.environ["GPUQUEUE_PROGRESS_URL"],
            json.dumps({"progress_percent": percent, "progress_message": message}).encode(),
            {
                "Authorization": "Bearer " + os.environ["GPUQUEUE_PROGRESS_TOKEN"],
                "Content-Type": "application/json",
            },
        ),
        timeout=5,
    )
```

- A field that is left out keeps its value; `null` clears it. Messages have at most 500 characters.
- The token works only for this address and this attempt, and only until the attempt ends.
  After that, the answer is `401`. Do not let a failed report stop your job.
- Progress never affects scheduling. The job always shows the latest report, but at most one every 10 seconds is
  added to its events.

## Memory estimates

`GET /estimates/memory?name=NAME&group=GROUP` returns `vram_gb` for jobs like those with this name and group that completed, the
number of `runs` it is based on, and the `highest_peak_mb` among them. `vram_gb` is `null` if there are fewer than 3. See
[how it is worked out](scheduler.md#memory-estimates). A job's own `peak_memory_mb` is the most its latest attempt used on one GPU,
or `null` if that was not measured.

## GPUs

`GET /gpus` includes GPUs that are no longer present. Check `telemetry.status`:

- `ok`: the metrics are current.
- `stale`: they are the last ones known and may be wrong.
- `unavailable`: there are none; `detail` says why.

A `null` metric is one the device does not report. `reservations` is what GPUQueue's own jobs declared, not measured use.

Disabling a GPU stops new jobs from being assigned to it. Jobs already assigned continue. The choice survives restarts.

`GET /gpus/history?minutes=60` returns a sample about every 10 seconds, kept in memory only. A `null` value was not reported, and
a longer distance between samples means that none were taken.

## Workers

`GET /workers` lists the [other machines](workers.md) that run jobs. `status` is `new` until a worker has connected, then `online` or
`offline`. `detail` says what is wrong with its GPUs. A GPU's or an attempt's `worker` is `null` on the daemon's own machine.

`POST /workers` with `{"name": "render-box"}` answers with a `token` that is shown only once. Removing a worker that has jobs gives
`409`, unless `?force=true` declares them interrupted.

The endpoints below `/worker`, without an s, are how workers talk to the daemon. They can change with every version, so do not use
them for anything else.

## Keys

Reading needs the role `viewer`, submitting and changing one's own jobs `submitter`, and everything else `admin`. A key that is not allowed to
do something gets `403 FORBIDDEN`. A job's `submitted_by` is the name of the key it was submitted with, or `null` if it is older than 1.0.

`POST /keys` with `{"name": "alice", "role": "submitter", "expires_in_days": 30}` answers with a `secret` that is shown only once. The
expiry is optional, for `renew`, too.

`GET /audit` lists changes, newest first, with the filters `actor`, `action`, and `target`. Actions are named like `job.cancel`,
`gpu.disable`, `worker.add`, and `key.remove`.

## Queue

`GET /queue` works out, for this request and with the scheduler's own rules, the order in which waiting jobs are considered and
what keeps each from starting. A job whose `reason` is `null` can start now. `assigned` has an entry for each GPU of a job. `hold`
names the GPUs being [kept free](scheduler.md#policies), and for which job. `limit` applies to waiting jobs; `waiting_total`
counts them all.

## Metrics

These are for programs that want JSON; for monitoring, use [`/metrics`](observability.md#prometheus). In `GET /system/metrics`, `jobs_by_status`, `active_attempts`, `reservations`, and `gpus` describe the present. Everything
else counts from `since`, when the daemon started. Automatic retries count as separate finished attempts.
`scheduler.delays` covers first attempts only.

`GET /system/statistics?days=7` comes from the database instead, so it survives restarts. `days` includes today, and
`utc_offset_minutes` decides when a day begins. Waits cover first attempts. `job_seconds` counts jobs that share a GPU in full.

## Errors

Every answer has an `X-Request-ID`, which also appears in the [log](observability.md#log).

```json
{"error": {"code": "INVALID_JOB", "message": "…", "details": {"problems": [{"field": "…", "message": "…"}]}}}
```

| Status | Codes |
| --- | --- |
| 400 | `MALFORMED_REQUEST`, `INVALID_JOB` (well formed, but against server policy), `INVALID_WORKER`, `INVALID_KEY` |
| 401 | `UNAUTHORIZED` |
| 403 | `FORBIDDEN` |
| 404 | `NOT_FOUND` |
| 405 | `METHOD_NOT_ALLOWED` |
| 409 | `CONFLICT`, `STALE_STATE`, `INVALID_STATE_TRANSITION`, `IDEMPOTENCY_KEY_REUSED` |
| 413 | `REQUEST_TOO_LARGE` |
| 422 | `VALIDATION_ERROR` |
| 500 | `INTERNAL_ERROR` |
