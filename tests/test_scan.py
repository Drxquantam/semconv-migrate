import pytest

from semconv_migrate.scan import scaled_grafana_unit


@pytest.mark.parametrize(
    ("unit", "factor", "expected"),
    [
        ("ms", 0.001, "s"),
        ("s", 1000.0, "ms"),
        ("µs", 0.001, "ms"),
        ("deckbytes", 1000.0, "decbytes"),
        ("kbytes", 1000.0, "bytes"),
        ("ms", 0.5, None),
        ("percent", 0.01, None),
    ],
)
def test_scaled_grafana_unit(unit: str, factor: float, expected: str | None) -> None:
    assert scaled_grafana_unit(unit, factor) == expected
