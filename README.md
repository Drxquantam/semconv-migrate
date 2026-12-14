<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/wordmark-dark.svg">
    <img alt="semconv-migrate" src="docs/assets/wordmark-light.svg" width="460">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/Drxquantam/semconv-migrate"><img alt="GitHub stars" src="https://img.shields.io/github/stars/Drxquantam/semconv-migrate?style=social"></a>
  <!-- Uncomment after the first PyPI release:
  <a href="https://pypi.org/project/semconv-migrate/"><img alt="PyPI" src="https://img.shields.io/pypi/v/semconv-migrate?label=pypi%20package&color=2dd4bf"></a>
  <a href="https://pypi.org/project/semconv-migrate/"><img alt="Python versions" src="https://img.shields.io/pypi/pyversions/semconv-migrate"></a>
  <a href="https://pypistats.org/packages/semconv-migrate"><img alt="Downloads per month" src="https://img.shields.io/pypi/dm/semconv-migrate?label=downloads%2Fmonth"></a>
  -->
  <a href="https://github.com/Drxquantam/semconv-migrate/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/Drxquantam/semconv-migrate/ci.yml?branch=main&label=CI"></a>
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
  <img alt="100% offline" src="https://img.shields.io/badge/runs-100%25%20offline-818cf8">
</p>

<p align="center">
  Find and fix Grafana dashboards and Prometheus alerts broken by OpenTelemetry renames.<br>
  Fully offline: your configs never leave your machine.
</p>

> Status: pre-alpha. Commands are stubs; see `docs/decisions/` for design decisions so far.

OpenTelemetry semantic conventions rename attributes and metrics between releases
(`http.method` -> `http.request.method`, `http.server.duration` in ms -> `http.server.request.duration`
in seconds). Nothing errors: dashboards silently show "No data" and alerts can never fire.
`semconv-migrate` scans the dashboard JSON and rule YAML in your repo, parses every PromQL
expression, and proposes exact, evidence-backed fixes, including threshold scaling for
unit changes.

For renames in application **source code**, see [Attrition](https://github.com/vignesh2027/attrition).

## Planned CLI

```
semconv-migrate scan [PATH] [--json|--sarif] [--fail-on safe|review|any]
semconv-migrate fix [PATH] [--include-review] [--transition] [--dry-run]
semconv-migrate explain FINDING_ID
semconv-migrate kb info
semconv-migrate kb build
```

## Development

```
uv sync
uv run pytest
uv run ruff check . && uv run mypy
```

## Contributing

Contributions are welcome! Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request,
and please follow our [Code of Conduct](CODE_OF_CONDUCT.md). Report security issues privately
(see [SECURITY.md](SECURITY.md)).

Licence: Apache-2.0.
