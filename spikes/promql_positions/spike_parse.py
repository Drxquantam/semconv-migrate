"""Spike: which tricky real-world expressions does promql-parser accept, and does str() round-trip?"""
import promql_parser as p

EXPRS = [
    'http_server_duration_bucket',
    'rate(http_server_duration_count{http_method="GET"}[5m])',
    'histogram_quantile(0.99, sum by (le, http_route) (rate(http_server_duration_milliseconds_bucket[5m]))) > 500',
    'sum(rate(http_server_request_duration_seconds_count{http_request_method=~"GET|POST"}[5m])) by (service_name)',
    'http_server_duration_count{http_method="GET"} or http_server_request_duration_seconds_count{http_request_method="GET"}',
    'sum without (instance) (rate(foo_total[1m] offset 5m))',
    'rate(foo_total[5m] @ 1609746000)',
    'max_over_time(rate(foo_total[1m])[1h:5m])',
    'a / on (job) group_left(http_method) b',
    '-foo > bool 1e3',
    'foo{__name__=~"http_server_.*", http_url!=""}',
    '{"http.server.request.duration", "http.request.method"="GET"}',
    '{__name__="http.server.request.duration"}',
    'label_replace(up, "dst", "$1", "http_method", "(.*)")',
    'count_values("http_method", foo)',
    'topk(5, sum by (http_method) (rate(foo[5m])))  # trailing comment',
    'sum(rate(foo[$__rate_interval])) by (http_method)',
    'sum(rate(foo{job="$job", http_method=~"${method:regex}"}[$__interval]))',
    'rate(foo[5m])\n  /\n  rate(bar[5m])',
    'foo > 0.5 unless on(job) bar',
]

for i, e in enumerate(EXPRS, 1):
    try:
        ast = p.parse(e)
        s = str(ast)
        print(f"{i:2} OK   roundtrip={'same' if s == e else 'DIFF'}  -> {s[:90]!r}")
    except Exception as ex:  # noqa: BLE001
        print(f"{i:2} FAIL {type(ex).__name__}: {str(ex)[:90]}")
