# Security policy

[Security](docs/security.md) describes what GPUQueue protects against and what it does not. In particular, anyone with a
key that may submit jobs can run commands as the daemon's user, and jobs are not isolated from each other. Those are documented limits, not
vulnerabilities.

## Reporting a vulnerability

Please do not open a public issue. Use **Report a vulnerability** under the repository's **Security** tab on GitHub, and
include the version, what an attacker needs, and what they gain.

Only the latest release receives fixes. They may break [compatibility](docs/compatibility.md) if there is no other way.
