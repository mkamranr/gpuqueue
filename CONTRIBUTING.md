# Contributing

## Setup

Needs Linux and [uv](https://docs.astral.sh/uv/). No GPU is needed.

```bash
uv sync
```

Before proposing a change, all of these must pass:

```bash
uv run pytest
```

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Changes to the [dashboard](docs/dashboard.md#development) also need Node 22, and a rebuild that is committed:

```bash
cd frontend && npm ci && npm run check && npm run build
```

With an NVIDIA GPU, please also run these, and say so with the GPU and driver version. Never report a hardware check as
passed if it ran without one.

```bash
uv run pytest -m nvidia -rs -s
```

```bash
uv run python scripts/acceptance.py
```

## Rules

[Architecture](docs/architecture.md) explains the structure. These rules protect users' work and must not be broken:

- Never run a job's command through a shell.
- Never signal a process by its PID alone; verify its identity.
- Never release a reservation before the processes are confirmed gone.
- Only `core.lifecycle` changes the status of jobs, attempts, and reservations.
- Never write keys, tokens, commands, or values of environment variables to the log or events.
- The SDK imports nothing else from GPUQueue.

Every fixed bug gets a test that fails without the fix. Tests wait for events rather than for time to pass, where possible.
Documentation describes what the code does now.

## Compatibility

[Compatibility](docs/compatibility.md) says what must not break. `tests/compatibility` fails if the API, configuration, SDK, plugin interface,
command line, or codes differ from what is recorded. After adding something, record it, and review the difference:

```bash
uv run python scripts/contract.py --update
```

It refuses to record something that breaks existing uses. Metrics are listed in `tests/api/test_metrics.py`. After changing one, also look at
`deploy/monitoring/`.

## Migrations

After changing `gpuqueue/database/models.py`:

```bash
export GPUQUEUE_DATABASE__URL=sqlite:////tmp/gpuqueue-dev.db
```

```bash
uv run alembic upgrade head
```

```bash
uv run alembic revision --autogenerate -m "describe the change"
```

Review what it generates; a test fails if migrations and models disagree. Never change a released migration.

## Releasing

1. All workflows are green, and `scripts/acceptance.py` has passed on a real GPU. Record the run in
   [Acceptance](docs/acceptance.md).
2. Set the version in `gpuqueue/__init__.py`, run `uv lock`, and update `CHANGELOG.md`. The version must fit what
   [Compatibility](docs/compatibility.md) promises.
3. Build into an empty `dist`, and try the wheel in a new environment:

   ```bash
   uv build --clear
   ```

4. Tag the commit `vX.Y.Z` and push the tag.
5. Publish. A version can never be replaced once it is on PyPI:

   ```bash
   uv publish
   ```
