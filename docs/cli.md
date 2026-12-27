# Command line

```bash
gpuqueue serve                                      # in one terminal
gpuqueue submit --vram 12 -- python generate.py     # in another; prints the job's ID
gpuqueue jobs logs --follow JOB_ID
```

`gpuqueue COMMAND --help` lists every option.

| Command | Purpose |
| --- | --- |
| `serve` | Run the daemon in the foreground |
| `status` | State of the daemon, its jobs, and its GPUs |
| `submit FILE`, `submit -- COMMAND...` | Queue a job |
| `jobs list`, `jobs get ID` | Find and inspect jobs |
| `jobs wait ID` | Wait until a job is over |
| `jobs cancel ID`, `jobs retry ID` | Stop a job; run it again |
| `jobs pause ID`, `jobs resume ID` | [Hold a job back](scheduler.md#pausing), or ask it to save its work and exit; queue it again |
| `jobs logs ID` | Print its output (`--stream stderr`, `--tail N`, `--attempt N`, `--follow`) |
| `jobs events ID` | Its history, including why it is waiting |
| `gpu list`, `gpu inspect UUID` | Telemetry and reservations |
| `gpu enable UUID`, `gpu disable UUID` | Allow or stop new jobs on a GPU |
| `worker add NAME`, `worker list`, … | Manage [other machines](workers.md) that run jobs |
| `worker join ADDRESS`, `worker run` | Make this machine a worker, and run it |
| `comfyui WORKFLOW...` | Run ComfyUI workflows, [inside a job](integrations.md#comfyui) |
| `with-server -- SERVER... -- CLIENT...` | Run a client against a server, [inside a job](integrations.md#model-servers) |
| `key add NAME --role ROLE`, `key list`, `key renew`, `key remove` | Manage [keys](security.md#keys-and-roles) for others |
| `key whoami` | Which key is in use, and what it allows |
| `audit` | [Who changed what](security.md#audit-trail) |
| `plugin list`, `plugin test-notifier NAME`, `plugin test-gpu` | Look at [plugins](plugins.md), and try them out |
| `mcp` | Serve [AI agents](integrations.md#ai-agents-mcp) |
| `config show` | Print the effective configuration |
| `version` | Print the version |

## Submitting

Everything after `--` is the command, passed on argument by argument. No shell interprets it; for pipes and the like, ask
for one: `-- bash -c 'a | b'`.

A command given this way starts in your **current directory** unless you use `--working-dir`. It does not inherit your
environment: `python` is looked up in the *daemon's* `PATH`, so give the full path of a virtual environment's interpreter
(`-- .venv/bin/python train.py`), and pass variables with `--env NAME=VALUE`. `--env NAME` copies the current value,
which keeps secrets out of the process list and your shell history.

A YAML file describes the same things; see [`examples/basic/job.yaml`](../examples/basic/job.yaml). Options override
the file. `gpuqueue submit -` reads it from standard input. In a file, `working_dir` must be absolute, and a job without
one starts in the home directory of the daemon's user.

The daemon refuses jobs that do not say how much memory they need with `--vram` (or `vram_gb`), unless it is configured to
allow them.

```bash
gpuqueue submit --gpus 2 --vram 20 -- .venv/bin/torchrun --nproc-per-node 2 train.py
```

- `--gpus 2` asks for two GPUs at once. `--vram` is per GPU.
- `--name train --vram auto` uses the [most that earlier jobs](scheduler.md#memory-estimates) with this name used, plus some headroom.
  It says how much that is, and fails if there are too few.
- `--group research` labels related jobs, for [quotas](scheduler.md#quotas) and [`--placement`](scheduler.md#placement).
- `--worker render-box` runs it on [another machine](workers.md#4-submit), and `--worker any` on whichever has room. The command and directory
  must exist there.
- `--pausable` says that the program [can pause](integrations.md#pausing).

## Connecting

On the daemon's machine, as its user, there is nothing to set up: the address and the key file come from the
[configuration](configuration.md). Otherwise:

```bash
export GPUQUEUE_ENDPOINT=https://gpu-box.example
export GPUQUEUE_API_KEY=...
```

`--endpoint` overrides the address. There is no option for the key, because other users could see it in the process list.
The key file is only used for the configured address, so its key is never sent anywhere else.

## Scripting

- Results go to stdout, errors and notes to stderr.
- `--output json` (`-o json`) prints the same fields as the [REST API](api.md). It is available on all commands but `serve`, `plugin test-notifier`, `plugin test-gpu`, `key remove`,
  `worker join`, `worker run`, and `worker remove`, the three [integrations](integrations.md), and `jobs logs`, which prints the output as it was captured.
- Text output is for people and may change. The rest is [promised to stay](compatibility.md).

| Exit code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Any other error |
| 2 | Wrong usage, or an invalid job |
| 3 | Configuration problem, or a key that is missing, wrong, or does not allow this |
| 4 | The daemon cannot be reached or is unhealthy |
| 5 | No such job, attempt, GPU, worker, or key |
| 6 | The current state does not allow this |
| 7 | `jobs wait`: the job is over but did not complete |
| 8 | `jobs wait`: `--timeout` ran out; the job continues |

[`examples/cli/run.sh`](../examples/cli/run.sh) runs a command as a job as if it were run directly.

If a submission fails with code 4, the job may still have been accepted. Use `--idempotency-key` to repeat it safely.
`jobs wait` also waits while a job is paused. Interrupting `jobs wait` or `jobs logs --follow` does not affect the job.
