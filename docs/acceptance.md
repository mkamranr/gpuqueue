# Acceptance

`scripts/acceptance.py` runs the release scenario against a real daemon with temporary data: two jobs that cannot run
together, waiting, output, progress, cancellation with a child that ignores SIGTERM, restart, and `kill -9`. The jobs allocate
GPU memory through the NVIDIA driver, and the script checks that they ran on the assigned GPU and that telemetry saw the
memory.

```bash
uv run python scripts/acceptance.py
```

It needs about 2.5 GB of free GPU memory and changes nothing outside its temporary directory.

## Results

| Version | Hardware | Result |
| --- | --- | --- |
| 0.1.0rc1 | None: simulated GPU, `--no-cuda` | Scenario passed. **Validates no hardware** |
| 0.2.0 | None: simulated GPU, `--no-cuda` | Scenario passed. **Validates no hardware** |
| 0.3.0 | None: simulated GPU, `--no-cuda` | Scenario passed. **Validates no hardware** |
| 0.4.0 | None: simulated GPU, `--no-cuda` | Scenario passed. **Validates no hardware** |
| 0.5.0 | None: simulated GPU, `--no-cuda` | Scenario passed. **Validates no hardware** |
| 1.0.0rc1 | None: simulated GPU, `--no-cuda` | Scenario passed. **Validates no hardware** |
| 1.0.0rc1 | NVIDIA RTX A6000 (49 GB), driver 595.99.02, Python 3.12.16, in the Docker image | **Passed with CUDA**, steps 1–17, 2026-12-28 |

No version may be published as a stable release before it has passed on a real GPU. 1.0.0rc1 has now passed on one.

## Release criteria

| Criterion | State |
| --- | --- |
| Fresh installation works | Docker image, on a real GPU server |
| Quickstart is reproducible | Yes, without a GPU |
| A test on a real NVIDIA GPU | Passed: RTX A6000, in Docker |
| Continuous integration is green | **Open**: full suite run on Linux in Docker (1261 passed; 3 failed because `examples/cli/run.sh` lost its executable bit in that copy, 2 needed `/etc/machine-id` and now skip without it); the GitHub workflows have yet to report |
| systemd units | Syntax checked only; never run as services |
| Alerts and Grafana dashboard | Tried with Prometheus and Grafana against a daemon with simulated GPUs |
| Workers | Tested as several processes on one computer; **open** between real machines |
