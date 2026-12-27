# Security

**Whoever can submit a job can run any command as the daemon's user.** Only give a key that can submit to people you would let log in
as that user, on the daemon's machine and on every [worker](workers.md).

## Keys and roles

The daemon creates the **main key** at its first start, in a file only its user can read. It allows everything. Give everybody and
everything else a named key with no more than they need:

```bash
gpuqueue key add alice --role submitter
```

| Role | Allows |
| --- | --- |
| `monitor` | Reading [`/metrics`](observability.md#prometheus), and nothing else |
| `viewer` | Also reading everything about jobs, including commands and output |
| `submitter` | Also submitting jobs, and stopping, retrying, pausing, and resuming the ones submitted with the same key |
| `admin` | Everything: all jobs, GPUs, workers, keys, and the audit trail |

- A key is shown once and stored as a hash. It works in `GPUQUEUE_API_KEY`, the SDK, and the dashboard, which offers only what the key
  allows. `gpuqueue key whoami` tells which one is in use.
- `--expires-in-days 30` limits how long it works. `gpuqueue key list` shows when each was last used.
- `gpuqueue key renew alice` replaces a key, and `gpuqueue key remove alice` revokes it. Both take effect at once. Jobs carry on, and
  a new key with the same name can change its predecessor's jobs.
- To replace the main key, delete its file and restart the daemon.

**How much a role protects depends on where jobs run.** `monitor` and `viewer` hold in any case. A `submitter`'s jobs, however, run as
the daemon's user if they run on its machine, and can read the main key there. So the difference between `submitter` and `admin` prevents
mistakes, not malice, unless the daemon's machine runs no jobs: set `gpu.backend: none` and use [workers](workers.md) for all of
them. Jobs on the same worker can still get at each other.

## Audit trail

```bash
gpuqueue audit
```

lists who submitted, stopped, or changed what, with the time, key, role, and request ID. Only an `admin` can read it. Attempts that were
refused are in the log instead. It is kept in the database for good, where a job on the daemon's machine could change it; see above.

## What GPUQueue does not protect against

- **Jobs are not isolated**, neither from each other nor from the daemon. They run as the same user, so a job can read the
  main API key, the database, and the output and environment of every other job, and can stop the daemon.
- **Resource limits are promises.** Nothing stops a job from using more GPU memory than it declared, or a GPU that it was not
  given. `CUDA_VISIBLE_DEVICES` is a setting, not a barrier.
- **Roles do not isolate** people whose jobs run as the same user; see [above](#keys-and-roles).
- Secrets in a job's `environment` are stored unencrypted in the database. Command lines and metadata can also be read back
  through the API.

If you need isolation, run the daemon in a container or virtual machine per group of users who trust each other.

## What it does

- **Network:** binds to loopback unless told otherwise, and refuses any other address without `security.allow_remote_access`
  *and* authentication.
- **Keys:** 256 random bits each. The daemon refuses to start if others can read the main key's file.
- **Requests** larger than 4 MiB are refused. There is no limit on how many are sent; let a reverse proxy do that if you need it.
- **Plugins** are only loaded if the configuration names them. They [run inside the daemon](plugins.md).
- **Webhooks** can be signed, are not redirected, and contain neither commands nor output.
- **Without authentication** (allowed on loopback only), every local user can submit jobs. Requests that come from web pages
  are refused, recognised by their `Host` and `Origin`.
- **The [dashboard](dashboard.md)** loads nothing from other sites, and tells the browser to run no other scripts and not to let
  other pages embed it. The browser keeps the key until the tab is closed, or until you sign out if you chose to stay signed in.
- **Jobs** never get the daemon's key or environment, except for [a short list](execution.md#what-a-job-sees) of harmless
  variables. The token for reporting progress works for nothing else and ends with the attempt.
- **Workers** each have their own token, stored as a hash, which can be [replaced or revoked](workers.md#managing-workers). It cannot
  submit or read jobs, except those assigned to that worker, whose environment it receives. Workers refuse unencrypted connections to
  other machines unless told otherwise.
- **Commands** are lists of arguments that no shell interprets.
- **Signals** only go to processes whose identity has been verified, not just their number.
- **Files:** the database, key, and job output are created readable by their owner only.
- **Logs** of the daemon contain no keys, tokens, commands, or values of environment variables.

## AI agents

`gpuqueue mcp` offers agents nothing that changes anything, unless it is started with `--allow-changes`. Then they can run any
command as the daemon's user. This protects against mistakes, not against an agent that can read the API key some other way. For a real limit, give it
a key of its own with the role `viewer`, and do not run it as the daemon's user. Job
output shown to an agent may contain text meant to mislead it.

## Limiting working directories

```yaml
security:
  allowed_working_dirs: [/srv/projects]
```

Jobs may then only *start* in these directories or below them, after resolving links, and must name one. This prevents
mistakes. It does not confine a job, which can still open any file that the user can.

## Remote access

The daemon speaks plain HTTP, so the key and all jobs would be readable on the network. Either leave it on loopback and use an
SSH tunnel:

```bash
ssh -N -L 8765:127.0.0.1:8765 gpu-box
```

or put a reverse proxy with TLS on the same machine. The daemon can stay on loopback for that, too. Keep authentication
enabled: the proxy makes everyone look local.

## Recommendations

- Whoever controls the daemon's machine can run commands on its workers, so protect it at least as well as them.
- Use a dedicated account that is not root. The daemon warns if it runs as root.
- Keep the main key for administration, and use named keys with an expiry for everything else.
- Look at `gpuqueue audit` now and then, and remove keys that are no longer used.
- Set `execution.log_retention_days` if job output may be sensitive or large.
