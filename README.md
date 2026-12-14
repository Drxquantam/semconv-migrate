# semconv-drift

Find and fix Grafana dashboards and Prometheus alerts broken by OpenTelemetry renames.
Fully offline: your configs never leave your machine.

> Status: pre-alpha. Commands are stubs; see `docs/decisions/` for design decisions so far.

OpenTelemetry semantic conventions rename attributes and metrics between releases
(`http.method` -> `http.request.method`, `http.server.duration` in ms -> `http.server.request.duration`
in seconds). Nothing errors: dashboards silently show "No data" and alerts can never fire.
`semconv-drift` scans the dashboard JSON and rule YAML in your repo, parses every PromQL
expression, and proposes exact, evidence-backed fixes, including threshold scaling for
unit changes.

For renames in application **source code**, see [Attrition](https://github.com/vignesh2027/attrition).

## Planned CLI

```
semconv-drift scan [PATH] [--json|--sarif] [--fail-on safe|review|any]
semconv-drift fix [PATH] [--include-review] [--transition] [--dry-run]
semconv-drift explain FINDING_ID
semconv-drift kb info
semconv-drift kb build
```

## Development

```
uv sync
uv run pytest
uv run ruff check . && uv run mypy
```

Licence: Apache-2.0.
