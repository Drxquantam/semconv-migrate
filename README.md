<p align="center">
  <img alt="semconv-migrate" src="https://raw.githubusercontent.com/Drxquantam/semconv-migrate/main/docs/assets/logo.png" width="460">
</p>

<p align="center">
  <a href="https://github.com/Drxquantam/semconv-migrate"><img alt="GitHub stars" src="https://img.shields.io/github/stars/Drxquantam/semconv-migrate?style=social"></a>
  <a href="https://pypi.org/project/semconv-migrate/"><img alt="PyPI" src="https://img.shields.io/pypi/v/semconv-migrate?label=pypi%20package&color=2dd4bf"></a>
  <a href="https://pypi.org/project/semconv-migrate/"><img alt="Python versions" src="https://img.shields.io/pypi/pyversions/semconv-migrate"></a>
  <a href="https://pypistats.org/packages/semconv-migrate"><img alt="Downloads per month" src="https://img.shields.io/pypi/dm/semconv-migrate?label=downloads%2Fmonth"></a>
  <a href="https://github.com/Drxquantam/semconv-migrate/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/Drxquantam/semconv-migrate/ci.yml?branch=main&label=CI"></a>
  <a href="https://github.com/Drxquantam/semconv-migrate/blob/main/LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
  <img alt="100% offline" src="https://img.shields.io/badge/runs-100%25%20offline-818cf8">
</p>

<p align="center">
  Find and fix Grafana dashboards and Prometheus alerts broken by OpenTelemetry renames.<br>
  Fully offline: your configs never leave your machine.
</p>

OpenTelemetry semantic conventions rename metrics and attributes between releases
(`http.method` -> `http.request.method`, `http.server.duration` in **ms** ->
`http.server.request.duration` in **seconds**). Nothing errors: dashboards silently show
"No data" and alerts can never fire.

`semconv-migrate` scans the Grafana dashboards and Prometheus rules in your repository, parses
every PromQL expression, and fixes what the renames broke:

- **Metric and label renames**, translated to Prometheus names exactly as the OTLP endpoint
  does (`http_server_duration_milliseconds_bucket` -> `http_server_request_duration_seconds_bucket`).
- **Unit changes**: thresholds are rescaled (`> 500` ms becomes `> 0.5` s), and so are Grafana
  panel units (`ms` -> `s`).
- **Labels everywhere they appear**: matchers, `by`/`without`, `on`/`ignoring`, `label_replace`,
  Grafana legends (`{{http_method}}`), template variables (`label_values(...)`) and alert
  templates (`{{ $labels.http_method }}`).
- **Evidence on every finding**: the semantic-conventions release, file and line that
  documents the rename.
- **Confidence levels**: `safe` (pure rename), `needs_review` (units or thresholds change),
  `manual` (no one-to-one replacement, e.g. `net.peer.name` -> `server.address` *or*
  `client.address`). Only `safe` changes are applied unless you ask for more.

It runs fully offline (the rename data ships with the package), never touches application code,
and verifies every rewrite before writing: the file must still parse and every changed query
must parse identically with both its own parser and the reference
[`promql-parser`](https://pypi.org/project/promql-parser/).

> **Warning: what this tool does not do**
>
> - **It does not know what your services send.** It knows the official names. If your SDKs or
>   Collector still send an old name, renaming it empties a panel that works today. Pass
>   [`--live-metrics`](https://github.com/Drxquantam/semconv-migrate#check-what-your-services-really-send) to check first, or `--transition` to
>   keep both names.
> - **It does not find other mistakes in a query.** A wrong label, a wrong filter or wrong maths
>   stays as it is. "No findings" means no known renames, not that the query is correct.
> - **It does not fix everything.** `manual` findings are explained but never changed.
>
> Run `fix --dry-run` and read the diff before you apply it. See also [Limitations](https://github.com/Drxquantam/semconv-migrate#limitations).

## Example

```console
$ semconv-migrate fix --include-review --dry-run examples/before
```

```diff
       - alert: HighP99Latency
         expr: |
           histogram_quantile(0.99,
-            sum by (le, http_method, http_route) (
-              rate(http_server_duration_milliseconds_bucket[5m])
+            sum by (le, http_request_method, http_route) (
+              rate(http_server_request_duration_seconds_bucket[5m])
             )
-          ) > 750
+          ) > 0.75
         annotations:
-          summary: "p99 latency for {{ $labels.http_method }} {{ $labels.http_route }} is high"
+          summary: "p99 latency for {{ $labels.http_request_method }} {{ $labels.http_route }} is high"
```

The full before/after pair is in [`examples/`](https://github.com/Drxquantam/semconv-migrate/blob/main/examples/). In CI, `promtool` checks that the
fixed rules fire on new-convention data exactly as the original rules fire on old data
([`scripts/promtool_e2e.py`](https://github.com/Drxquantam/semconv-migrate/blob/main/scripts/promtool_e2e.py)).

## Install

```
pipx install semconv-migrate      # or: pip install semconv-migrate
```

Requires Python 3.12+.

## Usage

```
semconv-migrate scan [PATHS...] [--format text|json|sarif|markdown] [-o FILE] [--fail-on safe|review|any]
semconv-migrate fix  [PATHS...] [--include-review] [--transition] [--live-metrics FILE] [--dry-run]
semconv-migrate explain FINDING_ID [PATHS...]
semconv-migrate kb info
semconv-migrate kb build --semconv-repo PATH --out FILE
semconv-migrate kb build --registry PATH --out FILE [--model-dir DIR] [--tags GLOB] [--name NAME]
```

`scan`, `fix`, `explain` and `kb info` accept `--extra-kb FILE` (repeatable) to add an internal
registry to the bundled data.

- `scan` exits `0` when clean, `1` when there are findings at or above `--fail-on`, and `2` on
  errors.
- `fix` applies `safe` changes; `--include-review` also applies unit and threshold changes.
  Running it twice changes nothing.
- `--transition` rewrites each affected query as `(old) or (new)`, so dashboards and alerts keep
  working while some services still emit the old names. Values keep their old unit.
- `--live-metrics FILE` and `--live-labels FILE` (also on `scan`) check which names your services
  really send before changing a query. See below.
- `explain` prints a finding (ids are in JSON and SARIF output) with its evidence links.

It finds queries in Grafana dashboard JSON (including nested rows and library panels), Grafana
dashboards embedded in Kubernetes ConfigMaps and grafana-operator resources, Prometheus rule
files, `PrometheusRule` resources and Grafana-managed alert rules. Non-Prometheus datasources
(Loki, Tempo and so on) are skipped. Use `.semconv-migrate-ignore` (gitignore syntax) to exclude
paths; `.gitignore` is honoured too.

### Check what your services really send

Semantic conventions say what a metric *should* be called. Your SDKs and Collector may not have
switched yet, and renaming a query too early empties a panel that works. Save the names your
Prometheus has seen in the last hour and pass them to `fix` (needs 0.3.0 or later):

```
curl -sG http://localhost:9090/api/v1/label/__name__/values --data-urlencode "start=$(date -d '1 hour ago' +%s)" -o metrics.json
curl -sG http://localhost:9090/api/v1/labels --data-urlencode "start=$(date -d '1 hour ago' +%s)" -o labels.json
semconv-migrate fix --include-review --live-metrics metrics.json --live-labels labels.json dashboards/
```

| Names found | What `fix` does |
|---|---|
| Only the old one | Leaves the query alone and lists it |
| Both | Rewrites it as `(old) or (new)` |
| Only the new one | Renames it |
| Neither | Renames it, as without the option |

If your services send a name from in between (a library can lag behind a second rename), that
name is used instead of the newest one. A text file with one name per line works too. The tool
only reads the files; it never contacts Prometheus.

Without the `start` time Prometheus may also return names that are no longer sent. The label list
covers the whole server, so a label counts as sent if any metric has it.

### GitHub Action

```yaml
- uses: Drxquantam/semconv-migrate@v0.2.0
  with:
    paths: dashboards rules
    fail-on: review
    # extra-kb: acme-kb.json   # optional: internal registries, space-separated
- uses: github/codeql-action/upload-sarif@v3
  if: always()
  with:
    sarif_file: semconv-migrate.sarif
```

The Markdown report is added to the job summary.

### pre-commit

```yaml
- repo: https://github.com/Drxquantam/semconv-migrate
  rev: v0.2.0
  hooks:
    - id: semconv-migrate        # report; or semconv-migrate-fix to apply safe fixes
```

### Internal semantic conventions

Many teams define their own attributes and metrics (`acme.tenant.id`,
`acme.checkout.duration`) in a registry next to the OpenTelemetry ones. Renames there break
dashboards and alerts in the same silent way. semconv-migrate can check them too, together with
the upstream renames. (Needs semconv-migrate 0.2.0 or later.)

**1. Mark renames in your registry YAML.** The registry must use the semantic-conventions
format (the one [Weaver](https://github.com/open-telemetry/weaver) reads), live in a git
repository, and keep the old name with a `deprecated:` entry instead of deleting it:

```yaml
groups:
  - id: metric.acme.checkout.latency
    type: metric
    metric_name: acme.checkout.latency
    brief: Checkout latency.
    instrument: histogram
    unit: ms
    stability: development
    deprecated:
      reason: renamed
      renamed_to: acme.checkout.duration   # a new unit (here s) comes from the new metric's entry
  - id: metric.acme.checkout.duration
    type: metric
    metric_name: acme.checkout.duration
    brief: Checkout duration.
    instrument: histogram
    unit: s
    stability: development
  - id: registry.acme
    type: attribute_group
    brief: Acme attributes.
    attributes:
      - id: acme.tenant
        type: string
        brief: Tenant.
        stability: development
        deprecated:
          reason: renamed
          renamed_to: acme.tenant.id
      - id: acme.tenant.id
        type: string
        brief: Tenant id.
        stability: development
```

- ``deprecated: "Replaced by `acme.tenant.id`."`` (a plain string) also works.
- A deprecation without a single clear replacement, such as `reason: obsoleted` or a note naming
  two targets, is reported as `manual` and never rewritten.
- An entry that is simply deleted is not detected. Keep it, marked `deprecated`.

**2. Build a knowledge base from the repository.** This only reads the local clone, with no
network access:

```
semconv-migrate kb build --registry ../acme-conventions --name acme --out acme-kb.json
```

| Option | Default | Meaning |
|---|---|---|
| `--model-dir` | `model` | Folder with the registry YAML. |
| `--tags` | every tag | Glob of release tags, such as `'conventions-*'`. The version is the `X.Y.Z` at the end of the tag name. |
| `--repo-url` | `origin` remote | Web address used for evidence links. |
| `--name` | name in the repository URL | Name shown in reports. |

Only committed files are read. With no matching tag, the current commit is used, and the build
says so.

**3. Scan or fix with both sources:**

```
semconv-migrate kb info --extra-kb acme-kb.json      # check what was loaded
semconv-migrate scan dashboards rules --extra-kb acme-kb.json
semconv-migrate fix  dashboards rules --extra-kb acme-kb.json --include-review
```

Reports name both sources, for example `semconv v1.45.0 + acme conventions-2.1.0`. Threshold
and unit changes work as they do for upstream metrics: `acme_checkout_latency_milliseconds > 800`
becomes `acme_checkout_duration_seconds > 0.8`. `--extra-kb` can be repeated. If two sources
define the same rename, the later file wins, so your registry can override upstream data.

**4. Use it in CI.** Either commit `acme-kb.json` next to your dashboards and rebuild it when the
registry changes, or build it in the workflow:

```yaml
- uses: actions/checkout@v5
- uses: actions/checkout@v5
  with:
    repository: acme/conventions   # your registry repository
    path: acme-conventions
    fetch-depth: 0                 # release tags are needed
- run: pipx run semconv-migrate kb build --registry acme-conventions --name acme --out acme-kb.json
- uses: Drxquantam/semconv-migrate@v0.2.0
  with:
    paths: dashboards rules
    extra-kb: acme-kb.json
```

With pre-commit, add the option to the hook:

```yaml
    - id: semconv-migrate
      args: [--extra-kb, acme-kb.json]
```

## Where the rename data comes from

[`src/semconv_migrate/data/kb.json`](https://github.com/Drxquantam/semconv-migrate/blob/main/src/semconv_migrate/data/kb.json) is built from the
[semantic-conventions](https://github.com/open-telemetry/semantic-conventions) repository,
releases v1.21.0 to v1.45.0: the deprecation entries in its model YAML and the tables in its
migration guides. Nothing is written by hand. Rebuild it from a local clone with
`semconv-migrate kb build`. Guide rows the builder cannot classify are listed in
[`docs/kb-build-report.txt`](https://github.com/Drxquantam/semconv-migrate/blob/main/docs/kb-build-report.txt) rather than guessed.

## Accuracy

On 1,563 queries from seven public repositories (the OpenTelemetry demo at four releases,
.NET Aspire samples, Grafana's intro-to-mltp, and kube-prometheus as a non-OpenTelemetry
control), every query parsed, every fix verified, and the control produced no findings. See
[`bench/`](https://github.com/Drxquantam/semconv-migrate/blob/main/bench/) for the method and numbers.

## Limitations

- Without `--live-metrics` the tool only knows what the conventions say, not what your services
  send. Use it, or `--transition`, unless everything has already switched.
- It finds renames, not other mistakes in a query, such as filtering a gRPC metric on an HTTP
  label.
- Template attribute renames (`k8s.pod.labels.<key>` -> `k8s.pod.label.<key>`) are not applied yet.
- Panel units are adjusted for `fieldConfig.defaults.unit` only, not for field overrides.
- Dashboards generated by jsonnet or other code should be fixed at the source; this tool edits
  the JSON and YAML files it finds.
- Recording rules are fixed where they are defined; queries that use a recording rule's output
  name are unaffected because that name does not change.

For renames in application **source code**, see [Attrition](https://github.com/vignesh2027/attrition).

## Development

```
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Design decisions are recorded in [`docs/decisions/`](https://github.com/Drxquantam/semconv-migrate/blob/main/docs/decisions/).

## Contributing

Contributions are welcome! Read [CONTRIBUTING.md](https://github.com/Drxquantam/semconv-migrate/blob/main/CONTRIBUTING.md) before opening a pull request,
and please follow our [Code of Conduct](https://github.com/Drxquantam/semconv-migrate/blob/main/CODE_OF_CONDUCT.md). Report security issues privately
(see [SECURITY.md](https://github.com/Drxquantam/semconv-migrate/blob/main/SECURITY.md)).

Licence: Apache-2.0. See [NOTICE](https://github.com/Drxquantam/semconv-migrate/blob/main/NOTICE) for the projects this one builds on.
