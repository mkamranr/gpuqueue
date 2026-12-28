# Troubleshooting

Start with:

```bash
gpuqueue status
```

## A job stays `WAITING`

```bash
gpuqueue jobs events JOB_ID
```

The last `job.waiting` or `scheduler.no_eligible_gpu` event gives a reason. `QUOTA_EXCEEDED` means that its group has reached its
[quota](scheduler.md#quotas), and `BEHIND_ANOTHER_JOB` that the [policy](scheduler.md#policies) keeps the order. Otherwise there is
a code for each GPU:

| Code | Meaning | What to do |
| --- | --- | --- |
| `INSUFFICIENT_MEMORY` | Too little memory is free now | Wait, or see who uses it with `gpuqueue gpu list` and `nvidia-smi` |
| `EXCEEDS_CAPACITY` | It would not even fit on an idle GPU | Lower `--vram`, or `gpu.safety_margin_gb` |
| `EXCLUSIVELY_RESERVED`, `IN_USE` | A job needs the GPU for itself | Wait. Jobs without `--vram` always do |
| `SAME_GROUP` | It wants a GPU without jobs of its group | Wait, or use another `--placement` |
| `KEPT_FREE` | The GPU is meant for a job that has waited longer | Wait. See [policies](scheduler.md#policies) |
| `DISABLED` | Switched off | `gpuqueue gpu enable UUID` |
| `UNREADABLE`, `NOT_DETECTED` | The driver does not answer for it | Check `nvidia-smi` |

`WORKER_UNAVAILABLE` and `WORKER_DISABLED` concern a whole [worker](workers.md). If no GPU is listed at all, see the next section.

## A worker is `offline`

On its machine, look at what `gpuqueue worker run` prints, or at `journalctl -u gpuqueue-worker`.

| Message | What to do |
| --- | --- |
| `Could not reach …` | Check the address, the proxy or tunnel, and that the daemon runs. It tries again by itself |
| `CERTIFICATE_VERIFY_FAILED` | Set `worker.ca_file` to the certificate of your own authority |
| `A valid worker token is required.` | It was removed or got a new token. `gpuqueue worker join` again |
| `Another process has connected as worker …` | Only one machine and process can use a token. Add a second worker |
| `… still has jobs on a different machine` | The token was used elsewhere, and jobs are still assigned there. A worker in a container without `/etc/machine-id` is identified by its state directory, so it also happens after that directory was lost: keep it on a volume, or mount the host's `/etc/machine-id` read-only |

Jobs that were running on it stay `RUNNING` until it is back. [Why, and what to do if it never is](workers.md#when-something-breaks).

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

GPUQueue shows the most that a job was seen using: `gpuqueue jobs get JOB_ID`, "Most VRAM used".

## A job stays `PAUSING`

Its program has not saved its work and exited yet, or does not look for the request at all; see
[Pausing](integrations.md#pausing). It runs on and can still finish. `gpuqueue jobs resume` withdraws the request, and
`gpuqueue jobs cancel` stops it without saving.

## `--vram auto` finds no measured jobs

It needs 3 completed jobs with the same name **and** group. If "Most VRAM used" is missing in `gpuqueue jobs get`, the driver's
process IDs may mean nothing to the daemon, as in most [containers](scheduler.md#memory-estimates).

## No output appears

Python holds back output that does not go to a terminal. Use `--env PYTHONUNBUFFERED=1`.

## `A valid API key is required`

Set `GPUQUEUE_API_KEY`, or run the command as the daemon's user; see [Connecting](cli.md#connecting).

## `This needs a key with the role ...`

`gpuqueue key whoami` shows which key is used and its [role](security.md#keys-and-roles). A `submitter` can only change jobs that were
submitted with the same key. On the daemon's machine, as its user, unset `GPUQUEUE_API_KEY` to use the main key.

## Notifications do not arrive

Run `gpuqueue plugin test-notifier NAME` on the daemon's machine. The daemon's log has the reasons under `notification.failed` and
`notification.dropped`. A new notifier only learns of what happens after the daemon was restarted with it.

## `status` says that the scheduler has an error

It has not completed a cycle for a minute, so no jobs start. The log says why under `scheduler.cycle_failed`; a full disk is the usual
reason.

## `Another GPUQueue daemon is already using ...`

One is running, perhaps as a service: `systemctl status gpuqueue`.

## A job stays `CANCELLING`

A process has not ended, even after SIGKILL. It is usually stuck in the driver, and its GPU is still in use, so GPUQueue
keeps it reserved. The daemon's log names the process (`process.termination_unconfirmed`). If it never ends, the machine has
to be restarted.
