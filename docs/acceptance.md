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
| 1.0.0rc1 | Real NVIDIA GPU | **Not yet run** |

No version may be published as a stable release before it has passed on a real GPU. That is why 1.0 is a release candidate.

## Release criteria

| Criterion | State |
| --- | --- |
| Fresh installation works | Wheel and Docker image, tested without a GPU |
| Quickstart is reproducible | Yes, without a GPU |
| A test on a real NVIDIA GPU | **Open** |
| Continuous integration is green | **Open**: the workflows have never run on GitHub |
| systemd units | Syntax checked only; never run as services |
| Alerts and Grafana dashboard | Tried with Prometheus and Grafana against a daemon with simulated GPUs |
| Workers | Tested as several processes on one computer; **open** between real machines |
