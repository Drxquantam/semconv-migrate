# 0002: Prometheus OTLP name translation: facts the translator must reproduce

Status: accepted (2026-12-14). Verified against upstream docs and source, not memory.

Sources:

- Prometheus config, `otlp:` section: https://prometheus.io/docs/prometheus/latest/configuration/configuration/
- Prometheus OTel guide: https://prometheus.io/docs/guides/opentelemetry/
- OTel spec, Prometheus compatibility: https://opentelemetry.io/docs/specs/otel/compatibility/prometheus_and_openmetrics/
- Reference implementation `prometheus/otlptranslator` (`main`): `strategy.go`,
  `metric_namer.go`, `unit_namer.go`, `label_namer.go`

## Strategies (`otlp.translation_strategy`)

| Value | Escape to `_` | Unit and type suffixes |
|---|---|---|
| `UnderscoreEscapingWithSuffixes` (**default**) | yes | yes |
| `NoUTF8EscapingWithSuffixes` | no (UTF-8 names) | yes |
| `UnderscoreEscapingWithoutSuffixes` | yes | no |
| `NoTranslation` (experimental) | no | no |

Docs give no introduction version and no deprecation for any value. Not yet answered:
which value each Prometheus release defaults to. Collect this before claiming per-version
support.

## Metric names (escaping path, `normalizeName`)

- Split on every char outside `[a-zA-Z0-9:]` (underscore included); drop empty tokens.
  So runs of separators collapse to one `_`, and leading and trailing ones vanish.
- Unit tokens are appended unless the main unit already appears as a **token** in the name
  (token match, not suffix match). Per-unit is `per_<word>`.
- `_total`: monotonic counters only. Every `total` token anywhere in the name is removed,
  then `total` is appended (`total.requests.count` -> `requests_count_total`).
- `_ratio`: only for unit `1` **and** gauge. Counters with unit `1` get no suffix.
- Leading digit: prefix `_`.
- The UTF-8 path (`NoUTF8EscapingWithSuffixes`) uses **suffix** matching instead of token
  matching. Implement both separately.

## Units

- Main units: `d h min s ms us ns`, `By KiBy MiBy GiBy TiBy kBy KBy MBy GBy TBy`,
  `m V A J W g`, `Cel Hz`, `%` -> `percent`, `1` -> empty.
- Per-units: `s m h d w mo y` -> `second minute hour day week month year`.
- `By/s` -> `bytes_per_second`. Unknown units pass through unchanged after cleaning.
- `{annotation}` parts produce no suffix (`{request}/s` -> `per_second`).
- The library has a `LegacyUnitMapping` mode (`TiBy` -> `tibibytes`, no `kBy`). The KB
  must record which translator behaviour a mapping assumes.

## Label keys

- Invalid chars -> `_`. Leading digit -> `key_` prefix. A leading single `_` -> `key_`
  prefix only under the deprecated `UnderscoreLabelSanitization`. `__reserved` is untouched.
- The spec says collapse multiple `_`. Prometheus's `label_name_preserve_multiple_underscores`
  defaults to `true`, which contradicts the spec. Support both via configuration.

## Resource attributes

- `service.name` -> `job` (`<service.namespace>/<service.name>` if a namespace is set);
  `service.instance.id` -> `instance`. Others go to `target_info` unless promoted
  (`promote_resource_attributes`). A rename of a resource attribute therefore affects
  `target_info` joins and promoted labels, not the metric's own labels by default.

## Corrections to the original brief

- `1` -> `_ratio` is gauge-only, not universal.
- Translation is token-based (`total` and units matched as tokens), so a naive
  "dots to underscores plus suffix" translator would be wrong on real names.
