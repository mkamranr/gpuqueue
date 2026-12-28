# Installation

GPUQueue needs Linux and the NVIDIA driver. Check the driver first:

```bash
nvidia-smi
```

To add another machine to a daemon that already runs, install it natively and see [Several machines](workers.md). Otherwise choose
one of:

- [**Native**](#native): jobs use the Python environments you already have on the machine. Simplest for most uses.
- [**Docker**](#docker): jobs run inside the container, so everything they need must be in the image or mounted.

> GPUQueue has not yet been validated on real NVIDIA hardware, and there is no release on PyPI yet. Install from a copy of
> the source, in whose directory the commands below are run.

## Native

Needs Python 3.12 or newer. These commands install to `/opt/gpuqueue`, with data in `/var/lib/gpuqueue`.

Create an account for the daemon. **Jobs run as this account too**, so it must not be root or have access to anything that
jobs should not touch:

```bash
sudo useradd --system --home-dir /var/lib/gpuqueue --shell /usr/sbin/nologin gpuqueue
```

```bash
sudo python3 -m venv /opt/gpuqueue
```

```bash
sudo /opt/gpuqueue/bin/pip install .
```

Use `".[comfyui,mcp]"` instead of `.` for these [integrations](integrations.md). Instead of a copy of the source, you can
install a release from PyPI, where GPUQueue is called **`gpuqueue-scheduler`**:
`sudo /opt/gpuqueue/bin/pip install gpuqueue-scheduler`. Note that `pip install gpuqueue` fetches an unrelated package.

```bash
sudo ln -s /opt/gpuqueue/bin/gpuqueue /usr/local/bin/gpuqueue
```

Run it as a service:

```bash
sudo cp deploy/gpuqueue.service /etc/systemd/system/
```

```bash
sudo systemctl daemon-reload
```

```bash
sudo systemctl enable --now gpuqueue
```

Check it. `GPU backend` must say `ok`:

```bash
sudo -H -u gpuqueue gpuqueue status
```

To use it from your own account, make yourself a [key](security.md#keys-and-roles). Whoever has it can run commands as `gpuqueue`:

```bash
export GPUQUEUE_API_KEY="$(sudo -H -u gpuqueue gpuqueue key add me --role admin)"
```

[Monitoring](observability.md) has alerts and a dashboard for the service.

```bash
gpuqueue submit --vram 1 --working-dir /tmp -- nvidia-smi
```

- **Settings** go in `/var/lib/gpuqueue/.config/gpuqueue/config.yaml`; see [Configuration](configuration.md). Restart the
  service afterwards. That stops running jobs.
- **Logs** of the daemon: `journalctl -u gpuqueue`. Output of jobs: `gpuqueue jobs logs ID`.
- **Project directories** must be readable by the `gpuqueue` account.
- The unit makes `/usr`, `/boot`, and `/etc` read-only for jobs.

## Docker

Also needs the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
on the host. **Without the host's driver and the toolkit, the container starts but has no GPUs**, and jobs stay `WAITING`.
Check them with an image that contains nothing of GPUQueue:

```bash
docker run --rm --gpus all ubuntu nvidia-smi
```

```bash
docker compose up -d --build
```

```bash
docker compose exec gpuqueue gpuqueue status
```

```bash
docker compose exec gpuqueue gpuqueue submit --vram 1 -- nvidia-smi
```

The image contains Python but no AI framework. Add what your jobs need, and use the result in `docker-compose.yml`:

```dockerfile
FROM gpuqueue
USER root
RUN pip install --no-cache-dir torch
USER gpuqueue
```

Mount projects and models as volumes. They must be readable, and outputs writable, by user ID 10001.

- The `data` volume holds the database, API key, job output, and configuration (`/data/.config/gpuqueue/config.yaml`).
- The container runs as a normal user, without capabilities, on a read-only filesystem. Jobs can write to `/data`, `/tmp`
  (in memory), and your volumes. No privileged mode is needed.
- The API is published on port `47613` of all the host's interfaces (set `GPUQUEUE_HOST_PORT` to choose another). Firewall it to trusted hosts, or change the mapping in `docker-compose.yml` to `127.0.0.1:` to allow this machine only. See [Security](security.md#remote-access) for safe remote access.
- To use the API from the host, get the key with
  `docker compose exec gpuqueue cat /data/.local/share/gpuqueue/api_key`.

## Upgrading

Read the [changelog](../CHANGELOG.md) first. From 1.0 on, only a new major version can [break](compatibility.md) how you use it.

With [workers](workers.md), upgrade the daemon and all of them. Stopping a worker stops its jobs, too.

Wait for running jobs to finish, because stopping the daemon stops them. Queued jobs are kept. Then install the new version
the same way and restart. The database is upgraded at startup, which an older version cannot undo, so back it up first.

## Backup

The database can be copied while the daemon runs, but only with SQLite's own tool:

```bash
sudo -u gpuqueue python3 -c "import sqlite3; sqlite3.connect('/var/lib/gpuqueue/.local/share/gpuqueue/gpuqueue.db').backup(sqlite3.connect('/var/lib/gpuqueue/backup.db'))"
```

The copy contains the environment variables of all jobs, which may be secret. To restore it, stop the daemon, put the copy in place of
`gpuqueue.db`, delete `gpuqueue.db-wal` and `gpuqueue.db-shm`, and start the daemon. Jobs that were running when it was made become
`INTERRUPTED`.
