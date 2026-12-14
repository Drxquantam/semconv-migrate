import json
from pathlib import Path
from typing import Any

import pytest

from semconv_migrate.translate.otlp import (
    LabelNamer,
    MetricNamer,
    MetricType,
    Strategy,
    TranslationError,
    UnitNamer,
)

CASES: dict[str, Any] = json.loads(
    (Path(__file__).parent.parent / "data" / "otlptranslator_cases.json").read_text(
        encoding="utf-8"
    )
)


@pytest.mark.parametrize("case", CASES["metric"], ids=lambda c: c["name"])
def test_metric_namer_matches_upstream(case: dict[str, Any]) -> None:
    n = case["namer"]
    namer = MetricNamer(
        namespace=n["namespace"],
        with_suffixes=n["with_suffixes"],
        utf8_allowed=n["utf8_allowed"],
        legacy_unit_mapping=n["legacy_unit_mapping"],
    )
    m = case["metric"]
    if case["want_error"]:
        with pytest.raises(TranslationError):
            namer.build(m["name"], m["unit"], MetricType(m["type"]))
    else:
        assert namer.build(m["name"], m["unit"], MetricType(m["type"])) == case["want"]
    if n["with_suffixes"]:
        unit = UnitNamer(
            utf8_allowed=n["utf8_allowed"], legacy_unit_mapping=n["legacy_unit_mapping"]
        )
        assert unit.build(m["unit"]) == case["want_unit"]


@pytest.mark.parametrize(
    "case",
    CASES["label"],
    ids=lambda c: (
        f"{c['label']!r}-utf8={c['utf8_allowed']}-us={c['underscore_sanitization']}"
        f"-pm={c['preserve_multiple_underscores']}"
    ),
)
def test_label_namer_matches_upstream(case: dict[str, Any]) -> None:
    namer = LabelNamer(
        utf8_allowed=case["utf8_allowed"],
        underscore_sanitization=case["underscore_sanitization"],
        preserve_multiple_underscores=case["preserve_multiple_underscores"],
    )
    if case["want_error"]:
        with pytest.raises(TranslationError):
            namer.build(case["label"])
    else:
        assert namer.build(case["label"]) == case["want"]


@pytest.mark.parametrize(
    ("strategy", "name", "unit", "mtype", "want"),
    [
        (
            Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES,
            "http.server.request.duration",
            "s",
            MetricType.HISTOGRAM,
            "http_server_request_duration_seconds",
        ),
        (
            Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES,
            "http.server.duration",
            "ms",
            MetricType.HISTOGRAM,
            "http_server_duration_milliseconds",
        ),
        (
            Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES,
            "db.client.connection.count",
            "{connection}",
            MetricType.NON_MONOTONIC_COUNTER,
            "db_client_connection_count",
        ),
        (
            Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES,
            "system.network.packet.dropped",
            "{packet}",
            MetricType.MONOTONIC_COUNTER,
            "system_network_packet_dropped_total",
        ),
        (
            Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES,
            "system.cpu.utilization",
            "1",
            MetricType.GAUGE,
            "system_cpu_utilization_ratio",
        ),
        (
            Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES,
            "process.cpu.time",
            "s",
            MetricType.MONOTONIC_COUNTER,
            "process_cpu_time_seconds_total",
        ),
        (
            Strategy.UNDERSCORE_ESCAPING_WITHOUT_SUFFIXES,
            "http.server.request.duration",
            "s",
            MetricType.HISTOGRAM,
            "http_server_request_duration",
        ),
        (
            Strategy.NO_UTF8_ESCAPING_WITH_SUFFIXES,
            "http.server.request.duration",
            "s",
            MetricType.HISTOGRAM,
            "http.server.request.duration_seconds",
        ),
        (
            Strategy.NO_TRANSLATION,
            "http.server.request.duration",
            "s",
            MetricType.HISTOGRAM,
            "http.server.request.duration",
        ),
    ],
)
def test_semconv_names(
    strategy: Strategy, name: str, unit: str, mtype: MetricType, want: str
) -> None:
    assert MetricNamer.from_strategy(strategy).build(name, unit, mtype) == want


def test_strategy_flags() -> None:
    assert Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES.should_escape
    assert Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES.should_add_suffixes
    assert not Strategy.NO_TRANSLATION.should_escape
    assert not Strategy.NO_TRANSLATION.should_add_suffixes
    assert Strategy.NO_UTF8_ESCAPING_WITH_SUFFIXES.should_add_suffixes
    assert Strategy.UNDERSCORE_ESCAPING_WITHOUT_SUFFIXES.should_escape


def test_label_for_strategy() -> None:
    esc = LabelNamer.from_strategy(Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES)
    assert esc.build("http.request.method") == "http_request_method"
    utf8 = LabelNamer.from_strategy(Strategy.NO_UTF8_ESCAPING_WITH_SUFFIXES)
    assert utf8.build("http.request.method") == "http.request.method"
