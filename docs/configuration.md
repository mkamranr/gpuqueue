# Configuration

Sources, from lowest to highest precedence:

1. Built-in defaults.
2. A YAML file: `--config`, else `$GPUQUEUE_CONFIG`, else `~/.config/gpuqueue/config.yaml`. The
   default file is optional; a file you name must exist.
3. Environment variables named `GPUQUEUE_<SECTION>__<KEY>`, e.g. `GPUQUEUE_SERVER__PORT=9000`.
4. Command-line options.

Unknown keys, invalid values, and near-miss variables such as `GPUQUEUE_SERVER_PORT` are errors.
`gpuqueue config show` prints the result.

| Key | Default | Meaning |
| --- | --- | --- |
| `server.host` | `127.0.0.1` | Bind address. Anything but loopback needs the two `security` settings below |
| `server.port` | `8765` | Bind port |
| `server.dashboard_enabled` | `true` | Serve the [dashboard](dashboard.md) at `/` |
| `database.url` | `sqlite:///~/.local/share/gpuqueue/gpuqueue.db` | SQLite only; absolute path or `~`; no credentials |
| `database.busy_timeout_ms` | `5000` | How long to wait for another writer |
| `scheduler.interval_ms` | `500` | Scheduler loop interval |
| `scheduler.aging_enabled` | `true` | Raise the priority of jobs as they wait |
| `scheduler.aging_interval_seconds` | `300` | Waiting time worth one priority level |
| `scheduler.max_aging_bonus` | `3` | Largest aging bonus, in priority levels |
| `scheduler.policy` | `backfill` | Whether jobs may pass one that does not fit: `backfill`, `reserve`, or `strict`. See [policies](scheduler.md#policies) |
| `scheduler.reserve_after_seconds` | `600` | With `reserve`: how long a job waits before GPUs are kept free for it |
| `scheduler.quotas` | `{}` | Limits [by group](scheduler.md#quotas): `max_jobs`, `max_gpus`, `max_vram_gb` |
| `scheduler.default_worker` | none | Where jobs run that do not say: `local` or `any`. See [workers](workers.md#4-submit) |
| `scheduler.worker_timeout_seconds` | `15` | How long a worker may be silent before it counts as offline |
| `gpu.backend` | `nvidia` | `nvidia`, a [plugin](plugins.md#writing-a-gpu-backend), or `none` if only [workers](workers.md) should run jobs |
| `gpu.options` | `{}` | Options of a plugin |
| `gpu.telemetry_interval_seconds` | `2` | Sampling interval |
| `gpu.stale_telemetry_seconds` | `5` | Age at which a sample is distrusted; must exceed the interval |
| `gpu.unbounded_min_free_gb` | `8` | Free memory needed to start a job that declares no VRAM |
| `gpu.safety_margin_gb` | `1.5` | Memory withheld from admission |
| `gpu.allow_unbounded_jobs` | `false` | Accept jobs that do not declare VRAM |
| `execution.default_timeout_seconds` | `3600` | Timeout for jobs that set none |
| `execution.termination_grace_seconds` | `10` | Delay between SIGTERM and SIGKILL |
| `execution.max_retries` | `3` | Upper bound on a job's retries |
| `execution.retry_backoff_seconds` | `10` | Delay before the first [retry](execution.md#retries); doubles each time. `0` for none |
| `execution.retry_backoff_max_seconds` | `600` | Longest delay |
| `execution.retry_interrupted` | `false` | Also retry jobs that were interrupted by the daemon stopping |
| `execution.log_directory` | `~/.local/share/gpuqueue/logs` | Job output |
| `execution.max_log_size_mb` | `100` | Limit per log |
| `execution.log_retention_days` | none | Delete output this long after an attempt ended. Kept forever by default |
| `execution.inherited_environment` | `[]` | Extra daemon variables that [jobs receive](execution.md#what-a-job-sees) |
| `notifications` | `{}` | Who is told about events, by name: `type`, `events`, `max_age_hours`, `options`. See [notifications](plugins.md#notifications) |
| `security.api_key_file` | `~/.local/share/gpuqueue/api_key` | The [main key](security.md#keys-and-roles); generated if missing |
| `security.authentication_enabled` | `true` | Require an API key. Must be true for a non-loopback bind |
| `security.allowed_working_dirs` | `[]` | Where jobs [may start](security.md#limiting-working-directories). Empty means anywhere |
| `security.allow_remote_access` | `false` | Must be true for a non-loopback bind |
| `worker.credentials_file` | `~/.config/gpuqueue/worker.json` | On a [worker](workers.md): the daemon's address and the token |
| `worker.state_directory` | `~/.local/share/gpuqueue/worker` | On a worker: its database, and output that is not yet sent |
| `worker.ca_file` | none | On a worker: certificates to trust instead of the system's |
| `worker.allow_plain_http` | `false` | On a worker: connect to another machine without TLS. Only for a VPN |
| `logging.level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `logging.format` | `json` | `json` or `console`; written to stderr |

Sizes in GB are binary: 1 GB is 1024 MB.
