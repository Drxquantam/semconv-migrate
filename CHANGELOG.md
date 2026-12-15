# Changelog

## Unreleased

- Internal semantic conventions: `kb build --registry PATH` builds a knowledge base from any git
  repository in semconv YAML format (own tag names, `--model-dir`, current commit when untagged,
  evidence links to its `origin` remote). `--extra-kb FILE` on `scan`, `fix`, `explain` and
  `kb info`, and the Action's `extra-kb` input, add it to the bundled data.

## 0.1.1

- Fix: constants that convert units (`x / 1000`, `x * 0.001`) are rescaled so the query keeps
  returning the same values; before, a renamed ms -> s metric could end up 1000x too small.
- Fix: `fix` no longer half-migrates a query that also needs a manual change (for example a
  label with no one-to-one replacement). Such queries, with their legends and panel units, are
  left unchanged and listed.

## 0.1.0

First release.

- `scan`, `fix`, `explain`, `kb info` and `kb build` commands.
- Knowledge base built from semantic-conventions v1.21.0 to v1.45.0, with evidence links.
- Span-aware PromQL parser cross-checked against `promql-parser`; Grafana variables supported.
- Port of prometheus/otlptranslator for all four translation strategies.
- Threshold and Grafana panel-unit scaling for unit changes; `--transition` mode.
- Reporters: terminal, JSON, SARIF 2.1.0 and Markdown.
- GitHub Action, pre-commit hooks, promtool end-to-end check and a real-world benchmark.
