# Installation

GPUQueue needs Linux and the NVIDIA driver. Check the driver first:

```bash
nvidia-smi
```

Choose one of:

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

Use `".[comfyui,mcp]"` instead of `.` for these [integrations](integrations.md). GPUQueue is not on PyPI, and
`pip install gpuqueue` would fetch a different package.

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

To use it from your own account, give yourself the key. Whoever has it can run commands as `gpuqueue`:

```bash
export GPUQUEUE_API_KEY="$(sudo cat /var/lib/gpuqueue/.local/share/gpuqueue/api_key)"
```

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
- The port is published on `127.0.0.1` only. Read [Security](security.md#remote-access) before changing that.
- To use the API from the host, get the key with
  `docker compose exec gpuqueue cat /data/.local/share/gpuqueue/api_key`.

## Upgrading

Wait for running jobs to finish, because stopping the daemon stops them. Queued jobs are kept. Then install the new version
the same way and restart. The database is upgraded at startup, which an older version cannot undo, so back it up first.

## Backup

The database can be copied while the daemon runs, but only with SQLite's own tool:

```bash
sudo -u gpuqueue python3 -c "import sqlite3; sqlite3.connect('/var/lib/gpuqueue/.local/share/gpuqueue/gpuqueue.db').backup(sqlite3.connect('/var/lib/gpuqueue/backup.db'))"
```

The copy contains the environment variables of all jobs, which may be secret.
