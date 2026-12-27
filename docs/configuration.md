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
| `gpu.backend` | `nvidia` | Hardware backend |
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
| `security.api_key_file` | `~/.local/share/gpuqueue/api_key` | The API key; generated if missing |
| `security.authentication_enabled` | `true` | Require the API key. Must be true for a non-loopback bind |
| `security.allowed_working_dirs` | `[]` | Where jobs [may start](security.md#limiting-working-directories). Empty means anywhere |
| `security.allow_remote_access` | `false` | Must be true for a non-loopback bind |
| `logging.level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `logging.format` | `json` | `json` or `console`; written to stderr |

Sizes in GB are binary: 1 GB is 1024 MB.
