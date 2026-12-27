# Security

**Whoever can submit a job can run any command as the daemon's user.** Only give the API key to people you would let log in
as that user.

## What GPUQueue does not protect against

- **Jobs are not isolated**, neither from each other nor from the daemon. They run as the same user, so a job can read the
  API key, the database, and the output and environment of every other job, and can stop the daemon.
- **Resource limits are promises.** Nothing stops a job from using more GPU memory than it declared, or a GPU that it was not
  given. `CUDA_VISIBLE_DEVICES` is a setting, not a barrier.
- **There is one key**, without separate users or permissions.
- Secrets in a job's `environment` are stored unencrypted in the database. Command lines and metadata can also be read back
  through the API.

If you need isolation, run the daemon in a container or virtual machine per group of users who trust each other.

## What it does

- **Network:** binds to loopback unless told otherwise, and refuses any other address without `security.allow_remote_access`
  *and* authentication.
- **API key:** 256 random bits, in a file only the daemon's user can read. The daemon refuses to start if others can read it.
- **Without authentication** (allowed on loopback only), every local user can submit jobs. Requests that come from web pages
  are refused, recognised by their `Host` and `Origin`.
- **The [dashboard](dashboard.md)** loads nothing from other sites, and tells the browser to run no other scripts and not to let
  other pages embed it. The browser keeps the key until the tab is closed, or until you sign out if you chose to stay signed in.
- **Jobs** never get the daemon's key or environment, except for [a short list](execution.md#what-a-job-sees) of harmless
  variables. The token for reporting progress works for nothing else and ends with the attempt.
- **Commands** are lists of arguments that no shell interprets.
- **Signals** only go to processes whose identity has been verified, not just their number.
- **Files:** the database, key, and job output are created readable by their owner only.
- **Logs** of the daemon contain no keys, tokens, commands, or values of environment variables.

## AI agents

`gpuqueue mcp` offers agents nothing that changes anything, unless it is started with `--allow-changes`. Then they can run any
command as the daemon's user. This protects against mistakes, not against an agent that can read the API key some other way. Job
output shown to an agent may contain text meant to mislead it.

## Limiting working directories

```yaml
security:
  allowed_working_dirs: [/srv/projects]
```

Jobs may then only *start* in these directories or below them, after resolving links, and must name one. This prevents
mistakes. It does not confine a job, which can still open any file that the user can.

## Remote access

The daemon speaks plain HTTP, so the key and all jobs would be readable on the network. Either leave it on loopback and use an
SSH tunnel:

```bash
ssh -N -L 8765:127.0.0.1:8765 gpu-box
```

or put a reverse proxy with TLS on the same machine. The daemon can stay on loopback for that, too. Keep authentication
enabled: the proxy makes everyone look local.

## Recommendations

- Use a dedicated account that is not root. The daemon warns if it runs as root.
- To replace the key, delete its file and restart the daemon.
- Set `execution.log_retention_days` if job output may be sensitive or large.
