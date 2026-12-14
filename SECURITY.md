# Security policy

## Reporting a vulnerability

Please **don't** report security problems in public issues or pull requests.

Use GitHub's private reporting instead: go to the
[Security tab](https://github.com/Drxquantam/semconv-migrate/security) and choose
**Report a vulnerability**. Only the maintainers can see the report.

Please include what's affected, steps to reproduce, and the impact you expect. We aim to
acknowledge reports within 7 days.

## Scope

semconv-migrate reads and rewrites local configuration files and runs offline. Reports we
especially want: anything that makes it send data over the network, write outside the
target path, execute content from scanned files, or corrupt files it rewrites.

## Supported versions

Until 1.0, only the latest release receives fixes.
