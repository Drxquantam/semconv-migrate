import pytest

from semconv_migrate.engine.analyze import analyze, apply_edits, format_number
from semconv_migrate.engine.models import Confidence, ExprResult, FindingKind
from semconv_migrate.kb.index import KBIndex, unit_factor


def fixed(src: str, index: KBIndex, *levels: Confidence) -> str:
    res = analyze(src, index)
    assert res.error is None, res.error
    allowed = set(levels) or {Confidence.SAFE}
    return apply_edits(src, [e for f in res.findings if f.confidence in allowed for e in f.edits])


def kinds(res: ExprResult) -> list[tuple[FindingKind, Confidence]]:
    return [(f.kind, f.confidence) for f in res.findings]


def test_safe_metric_and_label_rename(index: KBIndex) -> None:
    src = 'sum by (pool_name) (db_client_connections_usage{pool_name="main"})'
    assert fixed(src, index) == (
        "sum by (db_client_connection_pool_name) "
        '(db_client_connection_count{db_client_connection_pool_name="main"})'
    )


def test_unscoped_label_not_renamed_for_unrelated_metric(index: KBIndex) -> None:
    res = analyze('my_app_requests_total{http_method="GET"}', index)
    assert res.findings == []


def test_label_renamed_on_new_metric_with_old_label(index: KBIndex) -> None:
    src = 'http_server_request_duration_seconds_count{http_method="GET"}'
    assert (
        fixed(src, index) == 'http_server_request_duration_seconds_count{http_request_method="GET"}'
    )


def test_unit_change_threshold_scaled(index: KBIndex) -> None:
    src = (
        "histogram_quantile(0.99, sum by (le, http_method) "
        "(rate(http_server_duration_milliseconds_bucket[5m]))) > 500"
    )
    res = analyze(src, index)
    metric = next(f for f in res.findings if f.kind == FindingKind.METRIC_RENAME)
    assert metric.confidence == Confidence.REVIEW
    assert metric.new == "http_server_request_duration_seconds_bucket"
    out = fixed(src, index, Confidence.SAFE, Confidence.REVIEW)
    assert out == (
        "histogram_quantile(0.99, sum by (le, http_request_method) "
        "(rate(http_server_request_duration_seconds_bucket[5m]))) > 0.5"
    )
    assert fixed(src, index) == (
        "histogram_quantile(0.99, sum by (le, http_request_method) "
        "(rate(http_server_duration_milliseconds_bucket[5m]))) > 500"
    )


def test_average_latency_threshold(index: KBIndex) -> None:
    src = (
        "rate(http_server_duration_milliseconds_sum[5m]) / "
        "rate(http_server_duration_milliseconds_count[5m]) > 250"
    )
    out = fixed(src, index, Confidence.SAFE, Confidence.REVIEW)
    assert out.endswith("> 0.25")
    assert "http_server_request_duration_seconds_sum" in out


def test_count_rate_threshold_not_scaled(index: KBIndex) -> None:
    src = "sum(rate(http_server_duration_milliseconds_count[5m])) > 100"
    out = fixed(src, index, Confidence.SAFE, Confidence.REVIEW)
    assert out == "sum(rate(http_server_request_duration_seconds_count[5m])) > 100"


def test_threshold_on_left_side(index: KBIndex) -> None:
    src = "500 < histogram_quantile(0.9, rate(rpc_server_duration_milliseconds_bucket[5m]))"
    assert fixed(src, index, Confidence.SAFE, Confidence.REVIEW).startswith("0.5 <")


def test_threshold_from_grafana_variable_is_manual(index: KBIndex) -> None:
    src = "histogram_quantile(0.9, rate(rpc_server_duration_milliseconds_bucket[5m])) > $limit"
    res = analyze(src, index)
    assert (FindingKind.UNIT_CHANGE, Confidence.MANUAL) in kinds(res)


def test_le_matcher_is_manual(index: KBIndex) -> None:
    src = 'rate(http_server_duration_milliseconds_bucket{le="500"}[5m])'
    res = analyze(src, index)
    assert (FindingKind.UNIT_CHANGE, Confidence.MANUAL) in kinds(res)


def test_without_suffix_name_has_ambiguous_unit(index: KBIndex) -> None:
    src = "histogram_quantile(0.9, rate(http_server_duration_bucket[5m])) > 500"
    res = analyze(src, index)
    metric = next(f for f in res.findings if f.kind == FindingKind.METRIC_RENAME)
    assert metric.new == "http_server_request_duration_bucket"
    assert metric.confidence == Confidence.REVIEW
    assert (FindingKind.UNIT_CHANGE, Confidence.MANUAL) in kinds(res)


def test_removed_metric_is_manual(index: KBIndex) -> None:
    res = analyze("old_gone_bytes > 0", index)
    assert kinds(res) == [(FindingKind.REMOVED, Confidence.MANUAL)]


def test_conditional_and_split_labels_are_manual(index: KBIndex) -> None:
    src = 'http_server_request_duration_seconds_count{net_peer_name="a", http_target="/"}'
    res = analyze(src, index)
    assert kinds(res) == [
        (FindingKind.AMBIGUOUS, Confidence.MANUAL),
        (FindingKind.AMBIGUOUS, Confidence.MANUAL),
    ]
    assert all(not f.edits for f in res.findings)
    assert all(f.evidence and f.rename_ids for f in res.findings)


def test_utf8_names(index: KBIndex) -> None:
    src = '{"http.server.duration_milliseconds_count", "http.method"="GET"}'
    out = fixed(src, index, Confidence.SAFE, Confidence.REVIEW)
    assert out == '{"http.server.request.duration_seconds_count", "http.request.method"="GET"}'


def test_no_translation_names(index: KBIndex) -> None:
    src = 'sum by ("http.method") ({"db.client.connections.usage"})'
    assert fixed(src, index) == 'sum by ("http.request.method") ({"db.client.connection.count"})'


def test_name_matcher_rename(index: KBIndex) -> None:
    src = '{__name__="db_client_connections_usage", pool_name="x"}'
    assert fixed(src, index) == (
        '{__name__="db_client_connection_count", db_client_connection_pool_name="x"}'
    )


def test_name_regex_is_manual(index: KBIndex) -> None:
    res = analyze('{__name__=~"db_client_connections_.*"}', index)
    assert kinds(res) == [(FindingKind.AMBIGUOUS, Confidence.MANUAL)]


def test_value_rename(index: KBIndex) -> None:
    src = 'rpc_server_call_duration_seconds_count{rpc_system="apache_dubbo"}'
    assert fixed(src, index) == 'rpc_server_call_duration_seconds_count{rpc_system_name="dubbo"}'


def test_label_replace_source_label(index: KBIndex) -> None:
    src = 'label_replace(db_client_connections_usage, "p", "$1", "pool_name", "(.*)")'
    assert fixed(src, index) == (
        'label_replace(db_client_connection_count, "p", "$1", '
        '"db_client_connection_pool_name", "(.*)")'
    )


def test_mixed_sources_grouping_left_alone(index: KBIndex) -> None:
    src = "sum by (http_method) (http_server_request_duration_seconds_count or my_requests_total)"
    assert analyze(src, index).findings == []


def test_on_labels_renamed(index: KBIndex) -> None:
    src = (
        "rate(http_server_request_duration_seconds_sum[5m]) / on (http_method) "
        "rate(http_server_request_duration_seconds_count[5m])"
    )
    assert "on (http_request_method)" in fixed(src, index)


def test_grafana_variables_preserved(index: KBIndex) -> None:
    src = 'sum(rate(db_client_connections_usage{pool_name=~"$pool"}[$__rate_interval]))'
    assert fixed(src, index) == (
        'sum(rate(db_client_connection_count{db_client_connection_pool_name=~"$pool"}'
        "[$__rate_interval]))"
    )


def test_unit_byte_scaling(index: KBIndex) -> None:
    src = "jvm_mem_used_kb_kilobytes > 1024"
    out = fixed(src, index, Confidence.SAFE, Confidence.REVIEW)
    assert out == "jvm_mem_used_bytes > 1024000"


def test_clamp_bounds_scaled(index: KBIndex) -> None:
    src = "clamp_max(rate(rpc_server_duration_milliseconds_sum[5m]), 1000)"
    out = fixed(src, index, Confidence.SAFE, Confidence.REVIEW)
    assert out == "clamp_max(rate(rpc_server_call_duration_seconds_sum[5m]), 1)"


def test_bool_comparison(index: KBIndex) -> None:
    src = "rate(rpc_server_duration_milliseconds_sum[5m]) > bool 200"
    out = fixed(src, index, Confidence.SAFE, Confidence.REVIEW)
    assert out.endswith("> bool 0.2")


def test_idempotent(index: KBIndex) -> None:
    src = (
        "histogram_quantile(0.99, sum by (le, http_method) "
        "(rate(http_server_duration_milliseconds_bucket[5m]))) > 500"
    )
    once = fixed(src, index, Confidence.SAFE, Confidence.REVIEW)
    assert fixed(once, index, Confidence.SAFE, Confidence.REVIEW) == once
    assert analyze(once, index).findings == []


def test_transition_form_not_rewritten_again(index: KBIndex) -> None:
    old = 'db_client_connections_usage{pool_name="a"}'
    new = fixed(old, index)
    res = analyze(f"({old}) or ({new})", index)
    assert res.transitioned
    assert res.findings == []


def test_parse_error_reported(index: KBIndex) -> None:
    res = analyze("sum(", index)
    assert res.error is not None


def test_label_map(index: KBIndex) -> None:
    res = analyze("sum by (http_method) (http_server_request_duration_seconds_count)", index)
    assert res.label_map == {"http_method": "http_request_method"}


@pytest.mark.parametrize(
    ("old", "new", "factor"),
    [("ms", "s", 0.001), ("s", "ms", 1000.0), ("By", "kBy", 0.001), ("s", "By", None),
     ("{packet}", "By", None), ("s", "s", 1.0)],
)  # fmt: skip
def test_unit_factor(old: str, new: str, factor: float | None) -> None:
    assert unit_factor(old, new) == factor


def test_format_number() -> None:
    assert format_number(500 * 0.001) == "0.5"
    assert format_number(0.1 * 0.001) == "0.0001"
    assert format_number(250 * 0.001) == "0.25"
    assert format_number(1024 * 1000.0) == "1024000"


def test_name_regex_matching_old_and_new_names_is_fine(index: KBIndex) -> None:
    assert analyze('{__name__=~"db_client_connection.*"}', index).findings == []
    assert analyze('{__name__=~".+_bucket"}', index).findings == []


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        (
            "rate(http_server_duration_milliseconds_sum[5m]) / 1000",
            "rate(http_server_request_duration_seconds_sum[5m]) / 1",
        ),
        (
            "rate(http_server_duration_milliseconds_sum[5m]) * 0.001",
            "rate(http_server_request_duration_seconds_sum[5m]) * 1",
        ),
        (
            "1000 * rate(http_server_duration_milliseconds_sum[5m])",
            "1000000 * rate(http_server_request_duration_seconds_sum[5m])",
        ),
        (
            "rate(http_server_duration_milliseconds_sum[5m]) / 1000 > 0.5",
            "rate(http_server_request_duration_seconds_sum[5m]) / 1 > 0.5",
        ),
    ],
)
def test_arithmetic_constants_keep_query_output(index: KBIndex, src: str, expected: str) -> None:
    res = analyze(src, index)
    assert apply_edits(src, [e for f in res.findings for e in f.edits]) == expected
    assert res.result_scale == 1.0


def test_bucket_counts_divided_by_constant_keep_bucket_scale(index: KBIndex) -> None:
    src = (
        "histogram_quantile(0.9, sum by (le) "
        "(rate(http_server_duration_milliseconds_bucket[5m])) / 10)"
    )
    res = analyze(src, index)
    assert res.result_scale == pytest.approx(0.001)
    assert not any(f.kind == FindingKind.UNIT_CHANGE for f in res.findings)
