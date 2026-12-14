import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from semconv_migrate.promql import ast
from semconv_migrate.promql.check import CheckError, parse_checked
from semconv_migrate.promql.lexer import decode_string, encode_string
from semconv_migrate.promql.parser import ParseError, duration_seconds, parse

VALID = [
    "http_server_duration_bucket",
    'rate(http_server_duration_count{http_method="GET"}[5m])',
    "histogram_quantile(0.99, sum by (le, http_route) "
    "(rate(http_server_duration_milliseconds_bucket[5m]))) > 500",
    'sum(rate(http_server_request_duration_seconds_count{http_request_method=~"GET|POST"}[5m]))'
    " by (service_name)",
    'http_server_duration_count{http_method="GET"} or '
    'http_server_request_duration_seconds_count{http_request_method="GET"}',
    "sum without (instance) (rate(foo_total[1m] offset 5m))",
    "rate(foo_total[5m] @ 1609746000)",
    "max_over_time(rate(foo_total[1m])[1h:5m])",
    "max_over_time(rate(foo_total[1m])[1h:])",
    "a / on (job) group_left(http_method) b",
    "a * ignoring (instance) group_right b",
    "a + on() group_left c",
    "-foo > bool 1e3",
    '{"http.server.request.duration", "http.request.method"="GET"}',
    '{__name__="http.server.request.duration"}',
    '{__name__=~"http_server_.*", job="x"}',
    'label_replace(up, "dst", "$1", "http_method", "(.*)")',
    'count_values("http_method", foo)',
    "topk(5, sum by (http_method) (rate(foo[5m])))  # trailing comment",
    "rate(foo[5m])\n  /\n  rate(bar[5m])",
    "foo > 0.5 unless on(job) bar",
    "foo @ start()",
    "foo offset -5m",
    "foo[5m] offset 1m @ end()",
    "2 ^ 3 ^ 2",
    "-2 ^ 2",
    "a atan2 b",
    "time() - process_start_time_seconds > 3600",
    "vector(1)",
    "quantile(0.9, foo)",
    "sum(foo) by (a) / ignoring(b) sum(bar) by (a)",
    'foo{a="1" or b="2"}',
    'absent(up{job="x"} == 1)',
    "0x1F + Inf - NaN",
    'sum by ("http.request.method") (foo)',
    "rate(foo[1h30m])",
    "foo and bar or baz unless qux",
    "(sum(rate(a[5m])) / sum(rate(b[5m]))) * 100 > 5",
    'sum by (job) (rate(http_requests_total{status=~"5.."}[5m])) / sum by (job) '
    "(rate(http_requests_total[5m])) > 0.05",
    "max by (pod) (kube_pod_container_status_restarts_total) > bool 3",
    "group(foo)",
    "limitk(2, foo)",
    "sum(rate(foo[300]))",
    'label_join(up, "foo", ",", "src1", "src2")',
    "sort_desc(sum(foo) by (a))",
    "histogram_quantile(0.95, sum(rate(x_bucket[5m])) by (le)) * 1000",
    "foo * on(a) group_left() bar",
    "+foo",
    "- - 1",
    "sum by(le)(x)",
]

GRAFANA = [
    "sum(rate(foo[$__rate_interval])) by (http_method)",
    'sum(rate(foo{job="$job", http_method=~"${method:regex}"}[$__interval]))',
    "rate(foo[${__range}])",
    "sum(rate(${metric}_total[5m]))",
    'rate(http_requests_total{job=~"$job"}[$interval]) * $__interval_ms',
    "sum by ($group) (foo)",
    "topk($topn, foo)",
    "rate(foo[[[interval]]])",
]

INVALID = [
    "",
    "foo{",
    "sum(",
    'foo{__name__="bar"}',
    "foo[5m][5m]",
    "rate(foo[5m] offset)",
    'foo{a~"b"}',
    "1 > 2",
    "{}",
    'foo{a="b" c="d"}',
]


@pytest.mark.parametrize("src", VALID + GRAFANA)
def test_valid_expressions_agree_with_reference(src: str) -> None:
    parse_checked(src)


@pytest.mark.parametrize("src", INVALID)
def test_invalid_expressions_rejected(src: str) -> None:
    with pytest.raises(CheckError):
        parse_checked(src)


@pytest.mark.parametrize("src", VALID + GRAFANA)
def test_spans_slice_back_to_source(src: str) -> None:
    tree = parse(src)
    for node in ast.walk(tree):
        text = src[node.start : node.end]
        assert text.strip() == text, f"span of {type(node).__name__} has whitespace edges"
        if isinstance(node, ast.Selector) and node.name is not None:
            raw = src[node.name.start : node.name.end]
            assert (decode_string(raw) if node.name.quoted else raw) == node.name.value
            for m in node.all_matchers():
                raw = src[m.label.start : m.label.end]
                assert (decode_string(raw) if m.label.quoted else raw) == m.label.value
                assert decode_string(src[m.value.start : m.value.end]) == m.value.value
        if isinstance(node, ast.NumberLit):
            assert text == node.text


def test_unary_binds_looser_than_power() -> None:
    tree = parse("-2 ^ 2")
    assert isinstance(tree, ast.Unary)
    assert isinstance(tree.expr, ast.Binary)


def test_power_is_right_associative() -> None:
    tree = parse("2 ^ 3 ^ 2")
    assert isinstance(tree, ast.Binary)
    assert isinstance(tree.rhs, ast.Binary)


def test_comparison_operand_positions() -> None:
    src = "histogram_quantile(0.99, rate(x_bucket[5m])) > 500"
    tree = parse(src)
    assert isinstance(tree, ast.Binary)
    assert src[tree.rhs.start : tree.rhs.end] == "500"
    assert src[tree.op_start] == ">"


def test_dynamic_metric_name() -> None:
    tree = parse("sum(rate(${metric}_total[5m]))")
    sel = next(n for n in ast.walk(tree) if isinstance(n, ast.Selector))
    assert sel.name is not None
    assert sel.name.dynamic
    assert sel.name.value == "${metric}_total"


def test_duration_seconds() -> None:
    assert duration_seconds("1h30m") == 5400
    assert duration_seconds("500ms") == 0.5


def test_string_round_trip() -> None:
    for value in ['a"b', "a\\b", "plain", "new\nline"]:
        assert decode_string(encode_string(value)) == value
    assert decode_string("'it\\'s'") == "it's"
    assert decode_string("`raw\\n`") == "raw\\n"


def test_parse_error_type() -> None:
    with pytest.raises(ParseError):
        parse("foo{")


# -- property: random valid PromQL parses identically in both parsers -----------------------

_names = st.sampled_from(["foo", "http_server_duration_bucket", "a:b:c", "x_total", "up"])
_labels = st.sampled_from(["job", "le", "http_method", "instance"])
_values = st.sampled_from(["", "GET", "5..", 'q"uote', "a\\b"])
_ops = st.sampled_from(["=", "!=", "=~", "!~"])


@st.composite
def _selector(draw: st.DrawFn) -> str:
    name = draw(_names)
    matchers = draw(st.lists(st.tuples(_labels, _ops, _values), max_size=3))
    body = ", ".join(f"{label}{op}{encode_string(v)}" for label, op, v in matchers)
    braces: bool = draw(st.booleans())
    return f"{name}{{{body}}}" if matchers or braces else name


@st.composite
def _vector(draw: st.DrawFn, depth: int = 0) -> str:
    choice = draw(st.integers(0, 6 if depth < 3 else 1))
    if choice <= 1:
        return draw(_selector())
    if choice == 2:
        fn = draw(st.sampled_from(["rate", "increase", "irate", "max_over_time"]))
        rng = draw(st.sampled_from(["5m", "1h", "30s", "1h30m"]))
        return f"{fn}({draw(_selector())}[{rng}])"
    if choice == 3:
        agg = draw(st.sampled_from(["sum", "avg", "max", "count"]))
        labels = ", ".join(draw(st.lists(_labels, min_size=1, max_size=2, unique=True)))
        mod = draw(st.sampled_from(["by", "without"]))
        inner = draw(_vector(depth + 1))
        if draw(st.booleans()):
            return f"{agg} {mod} ({labels}) ({inner})"
        return f"{agg}({inner}) {mod} ({labels})"
    if choice == 4:
        op = draw(st.sampled_from(["+", "-", "*", "/", "and", "or", "unless"]))
        return f"{draw(_vector(depth + 1))} {op} {draw(_vector(depth + 1))}"
    if choice == 5:
        op = draw(st.sampled_from([">", "<", ">=", "==", "!="]))
        num = draw(st.sampled_from(["0", "0.5", "500", "1e3", "-5", "100"]))
        return f"{draw(_vector(depth + 1))} {op} {num}"
    return f"({draw(_vector(depth + 1))})"


@settings(max_examples=300, deadline=None)
@given(_vector())
def test_random_expressions_agree_with_reference(src: str) -> None:
    parse_checked(src)


@pytest.mark.parametrize(
    "src",
    [
        'sum(${metric:value}(otelcol_receiver_accepted_spans{job="$job"}[$__rate_interval]))'
        " by (receiver $grouping)",
        "sum by (job $grouping, instance) (up)",
        "$fn(up)",
        "a / on (job $extra) b",
    ],
)
def test_grafana_variables_in_function_and_grouping_positions(src: str) -> None:
    parsed = parse_checked(src)
    assert parsed.has_grafana_vars


@pytest.mark.parametrize(
    "src",
    [
        '1 - sum(:node_memory_MemAvailable_bytes:sum{cluster="a"})',
        "rate(x[5m:1m])",
        "max_over_time(rate(x[5m])[$__range:$__interval])",
    ],
)
def test_colon_names_and_subqueries(src: str) -> None:
    parse_checked(src)
