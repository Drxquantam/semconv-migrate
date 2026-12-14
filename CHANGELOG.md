# Changelog

## 0.1.0

First release.

- `scan`, `fix`, `explain`, `kb info` and `kb build` commands.
- Knowledge base built from semantic-conventions v1.21.0 to v1.45.0, with evidence links.
- Span-aware PromQL parser cross-checked against `promql-parser`; Grafana variables supported.
- Port of prometheus/otlptranslator for all four translation strategies.
- Threshold and Grafana panel-unit scaling for unit changes; `--transition` mode.
- Reporters: terminal, JSON, SARIF 2.1.0 and Markdown.
- GitHub Action, pre-commit hooks, promtool end-to-end check and a real-world benchmark.
