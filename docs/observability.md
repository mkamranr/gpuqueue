# Monitoring

| Question | Where |
| --- | --- |
| Is it working? | [`GET /api/v1/health`](#health) |
| How is it doing over time? | [`GET /metrics`](#prometheus), for Prometheus |
| Who should know when it breaks? | [Alerts](#alerts) |
| What happened to a job? | `gpuqueue jobs events ID`, or [notifications](plugins.md#notifications) |
| Who changed something? | [`gpuqueue audit`](security.md#audit-trail) |
| Why did it fail? | [The log](#log) |

## Health

`GET /api/v1/health` needs no key. It answers `200`, or `503` if jobs cannot start because of the daemon itself:

- `database`: whether it can be used.
- `scheduler`: an error if it has not completed a cycle for 60 seconds.
- `gpu_backend`: whether GPUs can be read. This does not change the status, because restarting the daemon would not help.

`gpuqueue status` shows the same, and exits with code 4 if the daemon is unhealthy.

## Prometheus

Make a key that can read the metrics and nothing else:

```bash
gpuqueue key add prometheus --role monitor
```

Store it in a file that Prometheus can read, and use it as in
[`deploy/monitoring/prometheus.yml`](../deploy/monitoring/prometheus.yml):

```yaml
scrape_configs:
  - job_name: gpuqueue
    authorization:
      credentials_file: /etc/prometheus/gpuqueue_key
    static_configs:
      - targets: ["127.0.0.1:8765"]
```

If Prometheus runs on another machine, it needs [an encrypted connection](security.md#remote-access), too.

| Metric, after `gpuqueue_` | Labels | |
| --- | --- | --- |
| `jobs` | `status` | Jobs, including finished ones |
| `oldest_waiting_job_age_seconds` | | Missing if none waits |
| `active_attempts` | | Attempts being looked after |
| `finished_attempts_total` | `status` | Attempts that ended |
| `scheduling_delay_seconds` | | Histogram: from submission to a GPU, for first attempts |
| `attempt_duration_seconds` | | Histogram: how long attempts ran |
| `recovered_attempts_total`, `surviving_attempts` | | Left behind by an earlier daemon: settled, still running |
| `gpu_info` | `gpu`, `index`, `name`, `worker` | Always 1. Join with it to get a GPU's name |
| `gpu_up`, `gpu_enabled` | `gpu` | Whether there is current telemetry; whether it takes jobs |
| `gpu_memory_total_bytes`, `…_used_bytes`, `…_free_bytes` | `gpu` | As the driver reports it |
| `gpu_memory_reserved_bytes`, `gpu_jobs` | `gpu` | What jobs declared; how many hold it |
| `gpu_utilization_ratio`, `gpu_temperature_celsius`, `gpu_power_watts` | `gpu` | |
| `worker_up`, `worker_enabled`, `worker_active_attempts` | `worker` | [Other machines](workers.md) |
| `scheduler_last_success_age_seconds` | | Stays below a second or so if all is well |
| `scheduler_cycle_duration_seconds`, `scheduler_failed_cycles_total` | | Histogram; counter |
| `http_requests_total` | `method`, `route`, `status` | |
| `http_request_duration_seconds` | `method`, `route` | Histogram |
| `notifications_total` | `notifier`, `result` | `delivered`, `failed` (tried again), `dropped` (given up) |
| `database_size_bytes`, `disk_free_bytes` | `used_for` | The second has labels `database` and `logs` |
| `build_info`, `start_time_seconds` | `version` | |

- **What is unknown is missing, not zero.** A GPU's readings disappear as soon as they are out of date, and `gpu_up` becomes 0.
- Counters and histograms start at zero with the daemon. `rate()` and `increase()` account for that.
- Jobs are not labels, because every job would add a series for good. Use the API for single jobs.

## Alerts

[`deploy/monitoring/gpuqueue-alerts.yml`](../deploy/monitoring/gpuqueue-alerts.yml) has rules for Prometheus: the daemon does not answer, the
scheduler is stuck, a GPU cannot be read, a worker is gone, a job waits for over 6 hours, most jobs fail, notifications are lost,
the disk is almost full, and requests fail. Adjust the limits to your use. After changing them, run their tests:

```bash
cd deploy/monitoring && promtool test rules gpuqueue-alerts.test.yml
```

## Grafana

Import [`deploy/monitoring/grafana-dashboard.json`](../deploy/monitoring/grafana-dashboard.json) under **Dashboards**, **New**, **Import**. It
expects the job in Prometheus to have a `gpuqueue_build_info` metric, whatever the job is called.

<img src="images/grafana.png" alt="The Grafana dashboard: state of the daemon, memory and load of two GPUs, waiting and running jobs, and how attempts ended" width="820">

This shows a real daemon with two **simulated** GPUs and stand-in jobs.

## Log

The daemon writes one JSON object a line to stderr, or readable text with `logging.format: console`. With systemd:

```bash
journalctl -u gpuqueue -o cat
```

Every answer has the header `X-Request-ID`, and every line that was logged because of a request has the same `request_id`. A request can
bring its own: up to 64 letters, digits, `.`, `_`, and `-`. The audit trail records it, too.

The log contains no keys, commands, or values of variables.
