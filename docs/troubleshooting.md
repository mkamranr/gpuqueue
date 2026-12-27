# Troubleshooting

Start with:

```bash
gpuqueue status
```

## A job stays `WAITING`

```bash
gpuqueue jobs events JOB_ID
```

The last `job.waiting` or `scheduler.no_eligible_gpu` event gives a code for each GPU:

| Code | Meaning | What to do |
| --- | --- | --- |
| `INSUFFICIENT_MEMORY` | Too little memory is free now | Wait, or see who uses it with `gpuqueue gpu list` and `nvidia-smi` |
| `EXCEEDS_CAPACITY` | It would not even fit on an idle GPU | Lower `--vram`, or `gpu.safety_margin_gb` |
| `EXCLUSIVELY_RESERVED`, `IN_USE` | A job needs the GPU for itself | Wait. Jobs without `--vram` always do |
| `DISABLED` | Switched off | `gpuqueue gpu enable UUID` |
| `UNREADABLE`, `NOT_DETECTED` | The driver does not answer for it | Check `nvidia-smi` |

If no GPU is listed at all, see the next section.

## The GPU backend is not `ok`

GPUQueue sees what the driver reports, so `nvidia-smi` must work **as the daemon's user**. In a container, the NVIDIA
Container Toolkit must also be [set up](installation.md#docker). GPUQueue tries again by itself; no restart is needed.

## A job fails at once

```bash
gpuqueue jobs get JOB_ID
```

```bash
gpuqueue jobs logs JOB_ID --stream stderr
```

- **`No such file or directory`:** the program is looked up in the *daemon's* `PATH`. Give its full path.
- **`ModuleNotFoundError`:** the wrong Python. Use the one in your virtual environment: `-- /path/.venv/bin/python a.py`.
- **`Permission denied`:** the daemon's user cannot read the file or directory.
- **A variable is missing:** jobs do not inherit your environment. Use `--env NAME`.

## CUDA out of memory

A job used more than it declared, or something outside GPUQueue uses the GPU. Find out how much the job needs at its peak
and raise its `--vram`. The CUDA context itself takes several hundred MB.

## No output appears

Python holds back output that does not go to a terminal. Use `--env PYTHONUNBUFFERED=1`.

## `A valid API key is required`

Set `GPUQUEUE_API_KEY`, or run the command as the daemon's user; see [Connecting](cli.md#connecting).

## `Another GPUQueue daemon is already using ...`

One is running, perhaps as a service: `systemctl status gpuqueue`.

## A job stays `CANCELLING`

A process has not ended, even after SIGKILL. It is usually stuck in the driver, and its GPU is still in use, so GPUQueue
keeps it reserved. The daemon's log names the process (`process.termination_unconfirmed`). If it never ends, the machine has
to be restarted.
