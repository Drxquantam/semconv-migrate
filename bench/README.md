# Benchmark

`bench/run.py` runs semconv-migrate over public repositories that contain Grafana dashboards and
Prometheus rules (`bench/corpus.toml` lists each one with its URL, ref and licence). For each
corpus it:

1. scans a copy and counts queries, parse failures and findings by confidence;
2. applies all `safe` and `needs_review` fixes; every rewritten file is re-extracted and every
   changed query re-parsed (and cross-checked against `promql-parser`) before it is written;
3. re-scans to confirm nothing fixable is left, i.e. that the fixes are complete and idempotent.

Reproduce:

```
# clone each repo in bench/corpus.toml at its ref into ./corpus/<dir>, then
uv run python bench/run.py --root ./corpus --out bench/RESULTS.md
```

## Results

Knowledge base: semantic-conventions v1.21.0 to v1.45.0. Windows 11, Python 3.12.

| Corpus | Commit | Files with queries | Queries | Not parsed | Safe | Review | Manual | Files fixed | Rewrite failures | Left after fix | Time (s) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| opentelemetry-demo 1.4.0 | `90d4816` | 4 | 91 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0.26 |
| opentelemetry-demo 1.8.0 | `9d77fdf` | 4 | 115 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0.26 |
| opentelemetry-demo 1.12.0 | `2d4661e` | 4 | 115 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0.32 |
| opentelemetry-demo main | `f9caaaf` | 13 | 285 | 0 | 2 | 18 | 22 | 2 | 0 | 13 | 1.16 |
| dotnet/aspire-samples | `f4d56b5` | 3 | 59 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0.78 |
| grafana/intro-to-mltp | `72a0910` | 1 | 9 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0.23 |
| kube-prometheus (non-OTel control) | `40d2b5f` | 9 | 889 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 1.68 |

Totals: 38 files, 1,563 queries, 0 parse failures, 0 rewrite failures.

## Reading the results

- **No false positives on the control.** kube-prometheus uses node-exporter, kube-state-metrics
  and cAdvisor names, not OpenTelemetry ones; all 889 queries come back clean.
- **Older demo releases are clean** because their dashboards query span-metrics
  (`calls_total`, `duration_milliseconds_bucket`), which are not semantic-convention metrics.
- **The current demo** queries RPC duration metrics that semantic conventions v1.39 replaced
  (`rpc.server.duration` in ms -> `rpc.server.call.duration` in s): 18 `needs_review` findings,
  because the unit changes (including a `/ 1000` ms-to-s conversion that becomes `/ 1`). The 22
  `manual` findings are attributes with no one-to-one replacement (`rpc.service`,
  `rpc.grpc.status_code`), `__name__` regexes whose selection changes, and one panel whose
  queries now mix units.
- **"Left after fix" is 13 there by design.** `fix` leaves a query unchanged when part of it
  needs a manual change: renaming the metric while it still filters on `rpc_grpc_status_code`
  would make an error-rate panel report 100% errors on new data. Those queries keep their
  `needs_review` findings and are listed by `fix`.
- aspire-samples already use the new HTTP names (`http_server_request_duration_seconds`).

Earlier runs of this benchmark found real bugs that are now fixed and covered by tests: generic
attribute names (`state`, `direction`) renamed on unrelated metrics, Grafana variables used as
function names, metric names starting with `:`, unit-conversion constants (`/ 1000`) not being
rescaled, and partial fixes of queries that also needed manual changes.

What this does not measure: recall against a hand-labelled ground truth. The e2e check in
`scripts/promtool_e2e.py` (run in CI) is the behavioural test: the fixed rules must fire on
new-convention data exactly as the original rules fire on old-convention data.
