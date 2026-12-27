# Dashboard

The daemon serves a web page at its own address, by default <http://127.0.0.1:8765>. Sign in with the API key:

```bash
cat ~/.local/share/gpuqueue/api_key
```

It works with every key but those of the role `monitor`, and offers only what the [role](security.md#keys-and-roles) allows. A key with the
role `viewer` suits a screen on the wall.

- **Overview** draws every GPU and every waiting job to one scale, in gigabytes, so you can see what would fit where. Below each
  GPU is the memory that is really in use, and why each job is waiting. Further down is the last hour of memory use and load.
  With [workers](workers.md), the GPUs are listed by machine, and you can turn a whole machine off for new jobs.
- **Jobs** lists all jobs. A job's page follows its output, tells what happened to it, and can stop, pause, or resume it, or try it again.
- **History** shows how jobs ended on each day, how long they waited and ran, and how much each GPU was used.

Jobs are submitted with the [command line](cli.md), [SDK](sdk.md), or [API](api.md), not on the page.

## Good to know

- To open it from another computer, use an [SSH tunnel](security.md#remote-access). Behind a reverse proxy, it needs a host name
  of its own; it does not work below a path such as `/gpuqueue/`.
- The key is kept until you close the tab, or, if you choose to stay signed in, until you sign out. Do that only on a computer
  that is yours.
- The last hour is kept in memory, and starts again when the daemon does. History comes from the database.
- A job's page shows at most the last million characters of output. `gpuqueue jobs logs` prints all that was kept.
- To turn the page off, set `server.dashboard_enabled` to `false`. The API is not affected.

## Development

The source is in `frontend/`: React, TypeScript, and Vite. It needs Node 22.

```bash
cd frontend && npm ci
```

This serves the page with live reloading and passes requests on to a daemon on port 8765, or to `GPUQUEUE_ENDPOINT`:

```bash
npm run dev
```

The built page is committed in `gpuqueue/dashboard/`, so that installing GPUQueue does not need Node. After changing the source,
check and rebuild it, and commit both:

```bash
npm run check && npm run build
```

`src/types.ts` describes the API by hand; `tests/api/test_dashboard.py` compares it with the server.
