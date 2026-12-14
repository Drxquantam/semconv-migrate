# 4. Generic attribute names are scoped to their namespace

## Context

Some deprecated attributes have un-namespaced names. The database registry deprecates an
attribute called `state` (-> `db.client.connection.state`); the Kubernetes migration guide renames
`direction` (-> `network.io.direction`) for the Collector's network metrics. Applied to every
metric, these renamed `state` on `system_cpu_time` and `direction` on `system_disk_io`, found
when benchmarking against the OpenTelemetry demo dashboards.

## Decision

A rename whose old name has no dot is never applied globally. It applies only to metrics in the
namespace its source covers: `model/<ns>/...` for registry files, `<ns>-migration.md` for
guides. If no metric is in that namespace, the rename is dropped and reported by `kb build`.

## Consequences

Generic names are only renamed where the source says so. A rename that really applied to
another namespace would be missed; that is the safer failure.
