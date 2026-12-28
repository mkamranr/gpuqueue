# Several machines

One daemon can run jobs on other machines, called **workers**. There is still one queue, one database, one API, and one
dashboard, all with the daemon. A worker watches its own GPUs, starts the jobs it is given, and sends back their output.

```mermaid
flowchart LR
    you["Dashboard · CLI · Python SDK"] --> daemon["Daemon<br>queue and scheduler"]
    a["Worker<br>render-box"] -- "HTTPS" --> daemon
    b["Worker<br>train-box"] -- "HTTPS" --> daemon
    a --> ja["Its jobs"]
    b --> jb["Its jobs"]
```

Workers connect to the daemon, never the other way round, so a worker needs no open port and can be behind a firewall.

> Tested with simulated GPUs and several processes on one computer, including broken connections and crashes. **Not yet tested
> between real machines or with real GPUs.**

## Before you start

- **Nothing is copied.** Programs, models, and data must already be on the worker, at the paths that the job names. A shared
  filesystem helps.
- **One job runs on one machine.** It can use several GPUs there, but GPUQueue does not start a program on several machines together, as
  training across machines would need.
- **Trust.** Whoever may submit jobs can run commands on every worker, as the user that the worker runs as. Whoever controls the
  daemon's machine can, too.
- Use the same version of GPUQueue everywhere.
- Do not run a daemon and a worker for the GPUs of the same machine. Neither would know what the other has promised. The daemon
  uses its own machine's GPUs without a worker.

## 1. Make the daemon reachable

The daemon speaks plain HTTP and listens on loopback only, which should stay so. Choose one:

- **A reverse proxy with TLS** on the daemon's machine, passing requests on to `127.0.0.1:8765`. It must allow request bodies of
  1 MB, and the address needs a host name of its own if you also want to use the dashboard there. With a certificate from your own
  authority, set `worker.ca_file` on the worker.
- **An SSH tunnel** from the worker. The address is then `http://127.0.0.1:8765`:

  ```bash
  ssh -N -L 8765:127.0.0.1:8765 gpu-box
  ```

- **A VPN.** Bind the daemon to its address there (`server.host` and `security.allow_remote_access`), and set
  `worker.allow_plain_http` on the worker. Without that setting, a worker refuses to send its token unencrypted to another machine.

## 2. Add the worker

On the daemon's machine. This prints a token, once:

```bash
gpuqueue worker add render-box
```

## 3. Join

On the other machine, [install GPUQueue](installation.md#native), and as the user that jobs should run as:

```bash
gpuqueue worker join https://gpu.example.com
```

It asks for the token, checks it, and keeps it in `~/.config/gpuqueue/worker.json`. Then run it:

```bash
gpuqueue worker run
```

For permanent use, install [`deploy/gpuqueue-worker.service`](../deploy/gpuqueue-worker.service) like the
[daemon's unit](installation.md#native), instead of it.

### With Docker

[`docker-compose.worker.yml`](../docker-compose.worker.yml) runs a worker in the same image as the daemon. It needs the NVIDIA
Container Toolkit, like the [daemon's container](installation.md#docker):

```bash
docker compose -f docker-compose.worker.yml build
docker compose -f docker-compose.worker.yml run --rm worker gpuqueue worker join https://gpu.example.com
docker compose -f docker-compose.worker.yml up -d
```

- The token and the worker's data are kept in the `worker-data` volume.
- The container uses the host's network and opens no port, so it can reach an SSH tunnel on the host's `127.0.0.1`.
- It mounts the host's `/etc/machine-id` read-only, and keeps the host's name, so the daemon recognises it after the
  container is recreated. Without them, a worker is identified by its data volume only, and losing that volume makes it a
  different machine to the daemon.
- `GPUQUEUE_WORKER_ALLOW_PLAIN_HTTP=true` in `.env` sets `worker.allow_plain_http`; mount a certificate and set
  `GPUQUEUE_WORKER__CA_FILE` for `worker.ca_file`.
- Jobs run inside the container, so mount their programs and data at the same paths, and extend the image with what they need.

## 4. Submit

```bash
gpuqueue submit --worker render-box --vram 12 --working-dir /srv/project -- .venv/bin/python render.py
```

| `--worker` | Where it runs |
| --- | --- |
| a name | On that worker |
| `any` | On whichever machine has room, chosen [as usual](scheduler.md#choosing-between-gpus) |
| `local` | On the daemon's machine |
| not given | `scheduler.default_worker`. Unless set, that is `local`, or `any` if the daemon has `gpu.backend: none` |

- Without `--working-dir`, a command starts in the directory you are in, and fails if the worker does not have it.
- All GPUs of a job are on one machine. A GPU number, such as `--gpu 1`, counts on the machine that is chosen.
- For a daemon that should only manage workers, set `gpu.backend` to `none`.
- Everything else works as it does for local jobs: output, progress, pausing, retries, quotas, cancelling.

## Managing workers

```bash
gpuqueue worker list
```

| Command | Purpose |
| --- | --- |
| `worker disable NAME`, `worker enable NAME` | Stop or allow new jobs. Those already there continue |
| `worker renew-token NAME` | Replace the token, for example because it leaked. Then `worker join` again and restart the worker |
| `worker remove NAME` | Remove it. Refused while it has jobs |
| `worker remove NAME --force` | Also then. See below |

## When something breaks

A job's GPU is only given to another once it is **certain** that the job's processes are gone. So if a worker cannot be asked,
the answer is to wait.

| What happens | Consequence |
| --- | --- |
| The connection breaks | Jobs on the worker carry on. It counts as offline after `scheduler.worker_timeout_seconds` (15). Then it gets no new jobs, and what it had not started goes back to the queue. Afterwards, output and results are caught up on |
| The daemon stops or crashes | The same. Restarting it does not disturb jobs on workers, unlike its own |
| `worker run` is stopped | It stops its jobs, which become `INTERRUPTED`, and says goodbye |
| `worker run` crashes | Its jobs carry on without supervision. Once restarted, it finds them again. When they end, they become `INTERRUPTED`, because their exit code is lost |
| The machine crashes | Its jobs stay `RUNNING` until it is back and `worker run` confirms that they are gone |
| The machine never comes back | Once you know that nothing runs there any more, `worker remove NAME --force` makes its jobs `INTERRUPTED` |

While a worker is offline, cancelling a job there has to wait until it is back.

Interrupted jobs are only retried with `execution.retry_interrupted`.

## Good to know

- **Settings:** the worker reads the [same configuration](configuration.md) from its own machine. Of it, `gpu` (telemetry only),
  `execution.inherited_environment`, `execution.max_log_size_mb`, `security.allowed_working_dirs`, `worker`, and `logging` matter
  there. What decides about scheduling is set at the daemon.
- **Delays:** a worker calls about every 2 seconds (`gpu.telemetry_interval_seconds`), so a job starts and stops that much later
  than a local one. Output arrives about every second.
- **Identity:** a token belongs to one machine at a time. If a second process uses it, the first one stops. While jobs are
  running, a token from another machine is refused.
- **Progress:** programs report directly to the daemon, at the address the worker uses. With `worker.ca_file`, jobs also get
  `GPUQUEUE_CA_FILE`, which the [helpers](integrations.md#python-and-pytorch) use.
- **Data:** a worker keeps a small database and output that is not yet sent in `~/.local/share/gpuqueue/worker`. It deletes both
  once the daemon has them.

## How it works

A worker sends its whole state with each call: GPU readings, what it has accepted, and how each attempt is doing. The answer says
what should be different. Because of that, any call or answer can be lost, and the next one puts it right.

Starting a job takes two steps, so that it can never run twice. The daemon *offers* it, the worker says that it has *accepted*, and
only then is it told to start. Until that moment the daemon can take the offer back from a worker that has gone silent, because no
process can exist. After it, only the worker can say that the job is over.

The daemon stores workers' tokens as hashes. They are accepted for nothing but the workers' own part of the API, and the API key is
not accepted there.
