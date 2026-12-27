# Compatibility

GPUQueue uses version numbers of the form MAJOR.MINOR.PATCH. **From 1.0 on, only a new major version may break what is promised
here.** Versions with `rc` in them are candidates: they are meant to keep the promise, and it begins with the final 1.0.0.

## What is promised

| Part | Promise |
| --- | --- |
| REST API below `/api/v1` | Requests that work keep working and mean the same. Fields of answers stay, with their types |
| `/metrics` | Names, labels, types, and units of metrics stay |
| Python: `gpuqueue`, `gpuqueue.sdk`, `gpuqueue.integrations.job` | Names, arguments, fields, and exceptions stay |
| [Plugins](plugins.md): `gpuqueue.plugins` | The same. GPUQueue asks plugins for nothing more than before |
| Command line | Commands, options, exit codes, and `--output json` stay |
| Configuration | Settings and variables stay valid. Defaults can change if the changelog says so |
| Webhooks | Headers, the signature, and the fields of the body stay |
| Inside a job | The [variables](execution.md#what-a-job-sees), exit code 75 for pausing, and how progress is reported stay |
| Database | Every later version can upgrade it from 0.1 or newer |

## What can be added at any time

Programs that use GPUQueue must cope with these, and the SDK does:

- new endpoints, commands, options, settings, and metrics;
- new fields in answers, and new optional fields in requests;
- new values where a list can grow: statuses, kinds of event, error codes, reasons for waiting, and audited actions.

## What is not promised

- Text for people: messages, tables of the command line, the log, and the dashboard's page.
- Every other Python module, the tables of the database, and files in the data directory.
- The endpoints below `/api/v1/worker`, which daemon and workers use among themselves. **Use the same version everywhere.**
- What the scheduler decides. Which job starts first can change with a better rule; that a job is never given memory which is
  promised to another cannot.
- Going back to an older version, because the database is upgraded. Make [a copy](installation.md#backup) first.
- Security fixes may break any of this if there is no other way. The changelog then says so at the top.

## Different versions together

| | |
| --- | --- |
| Newer daemon, older SDK or command line | Works, as long as the major version is the same |
| Older daemon, newer SDK or command line | Works, except for what the daemon does not know, which it refuses |
| Daemon and worker | Same version |

## Removing something

It is first marked as deprecated in the documentation and changelog of a minor version, together with what to use instead. It
is removed in the next major version, and at the earliest after six months.

Python versions are supported until they no longer get security fixes themselves. Dropping one takes a minor version.

## How it is checked

[`tests/compatibility/contract.json`](../tests/compatibility/contract.json) records the REST API, configuration, SDK, plugin interface,
commands, exit codes, and error codes. A test fails if a change breaks one of them, or if something was added without being recorded.
It compares structure, not meaning; the other tests are there for that.
