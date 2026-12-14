"""Port of prometheus/otlptranslator: OTel metric and attribute names to Prometheus names.

Ported from https://github.com/prometheus/otlptranslator (Apache-2.0, The Prometheus Authors),
commit 4bbfd7babf90d6dd923909a8d5729bc5bbc6809c. Behaviour is checked against that
repository's own test tables in tests/data/otlptranslator_cases.json.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class TranslationError(ValueError):
    """A name cannot be translated into a valid Prometheus name."""


class MetricType(StrEnum):
    UNKNOWN = "unknown"
    NON_MONOTONIC_COUNTER = "non_monotonic_counter"
    MONOTONIC_COUNTER = "monotonic_counter"
    GAUGE = "gauge"
    HISTOGRAM = "histogram"
    EXPONENTIAL_HISTOGRAM = "exponential_histogram"
    SUMMARY = "summary"


class Strategy(StrEnum):
    """Values of Prometheus' `otlp.translation_strategy`."""

    UNDERSCORE_ESCAPING_WITH_SUFFIXES = "UnderscoreEscapingWithSuffixes"
    UNDERSCORE_ESCAPING_WITHOUT_SUFFIXES = "UnderscoreEscapingWithoutSuffixes"
    NO_UTF8_ESCAPING_WITH_SUFFIXES = "NoUTF8EscapingWithSuffixes"
    NO_TRANSLATION = "NoTranslation"

    @property
    def should_escape(self) -> bool:
        return self in (
            Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES,
            Strategy.UNDERSCORE_ESCAPING_WITHOUT_SUFFIXES,
        )

    @property
    def should_add_suffixes(self) -> bool:
        return self in (
            Strategy.UNDERSCORE_ESCAPING_WITH_SUFFIXES,
            Strategy.NO_UTF8_ESCAPING_WITH_SUFFIXES,
        )


UNIT_MAP: dict[str, str] = {
    "d": "days", "h": "hours", "min": "minutes", "s": "seconds", "ms": "milliseconds",
    "us": "microseconds", "ns": "nanoseconds",
    "By": "bytes", "KiBy": "kibibytes", "MiBy": "mebibytes", "GiBy": "gibibytes",
    "TiBy": "tebibytes", "kBy": "kilobytes", "KBy": "kilobytes", "MBy": "megabytes",
    "GBy": "gigabytes", "TBy": "terabytes",
    "m": "meters", "V": "volts", "A": "amperes", "J": "joules", "W": "watts", "g": "grams",
    "Cel": "celsius", "Hz": "hertz", "1": "", "%": "percent",
}  # fmt: skip
LEGACY_UNIT_MAP: dict[str, str] = {k: v for k, v in UNIT_MAP.items() if k != "kBy"} | {
    "TiBy": "tibibytes"
}
PER_UNIT_MAP: dict[str, str] = {
    "s": "second", "m": "minute", "h": "hour", "d": "day", "w": "week", "mo": "month", "y": "year",
}  # fmt: skip


def _is_metric_char(c: str) -> bool:
    return ("a" <= c <= "z") or ("A" <= c <= "Z") or ("0" <= c <= "9") or c == ":"


def _is_label_char(c: str) -> bool:
    return ("a" <= c <= "z") or ("A" <= c <= "Z") or ("0" <= c <= "9")


def _is_not_metric_or_underscore(c: str) -> bool:
    return not (_is_metric_char(c) or c == "_")


def _is_ascii_digit(c: str) -> bool:
    return "0" <= c <= "9"


def _fields(s: str, is_sep: Callable[[str], bool]) -> list[str]:
    """Go strings.FieldsFunc: split on separator runes, dropping empty fields."""
    out: list[str] = []
    cur: list[str] = []
    for c in s:
        if is_sep(c):
            if cur:
                out.append("".join(cur))
                cur = []
        else:
            cur.append(c)
    if cur:
        out.append("".join(cur))
    return out


def _collapse_underscores(s: str) -> str:
    out: list[str] = []
    for c in s:
        if c == "_" and out and out[-1] == "_":
            continue
        out.append(c)
    return "".join(out)


def _clean_up_unit(unit: str) -> str:
    replaced = "".join(c if _is_metric_char(c) else "_" for c in unit)
    collapsed = _collapse_underscores(replaced)
    return collapsed[1:] if collapsed.startswith("_") else collapsed


def build_unit_suffixes(unit: str, legacy_unit_mapping: bool = False) -> tuple[str, str]:
    """Return (main, per-unit) suffixes for an OTel unit: 'By/s' -> ('bytes', 'per_second')."""
    tokens = unit.split("/", 1)
    main = per = ""
    unit_map = LEGACY_UNIT_MAP if legacy_unit_mapping else UNIT_MAP
    main_otel = tokens[0].strip()
    if main_otel and "{" not in main_otel and "}" not in main_otel:
        main = unit_map.get(main_otel, main_otel)
    if len(tokens) > 1 and tokens[1] != "":
        per_otel = tokens[1].strip()
        if per_otel and "{" not in per_otel and "}" not in per_otel:
            per = PER_UNIT_MAP.get(per_otel, per_otel)
        if per:
            per = "per_" + per
    return main, per


def _remove_item(tokens: list[str], value: str) -> list[str]:
    return [t for t in tokens if t != value]


def _add_unit_tokens(tokens: list[str], main: str, per: str) -> list[str]:
    if main in tokens:
        main = ""
    if per == "per_":
        per = ""
    else:
        per = per.removesuffix("_")
        if per in tokens:
            per = ""
    if per:
        main = main.removesuffix("_")
    if main:
        tokens = [*tokens, main]
    if per:
        tokens = [*tokens, per]
    return tokens


def _trim_suffix_and_delimiter(name: str, suffix: str) -> str:
    if name.endswith(suffix) and len(name.encode()) > len(suffix.encode()) + 1:
        return name[: len(name) - (len(suffix) + 1)]
    return name


@dataclass(frozen=True)
class MetricNamer:
    """Builds the Prometheus metric name for an OTel metric (otlptranslator MetricNamer)."""

    namespace: str = ""
    with_suffixes: bool = True
    utf8_allowed: bool = False
    legacy_unit_mapping: bool = False

    @classmethod
    def from_strategy(cls, strategy: Strategy, namespace: str = "") -> MetricNamer:
        return cls(
            namespace=namespace,
            with_suffixes=strategy.should_add_suffixes,
            utf8_allowed=not strategy.should_escape,
        )

    def build(self, name: str, unit: str, metric_type: MetricType) -> str:
        """Return the Prometheus name; raise TranslationError when the result is invalid."""
        if self.utf8_allowed:
            return self._build_utf8(name, unit, metric_type)
        return self._build_compliant(name, unit, metric_type)

    def _build_compliant(self, name: str, unit: str, metric_type: MetricType) -> str:
        if self.with_suffixes:
            result = _normalize_name(
                name, unit, metric_type, self.namespace, self.legacy_unit_mapping
            )
        else:
            metric_name = "_".join(_fields(name, _is_not_metric_or_underscore))
            if self.namespace:
                ns = "_".join(_fields(self.namespace, _is_not_metric_or_underscore))
                result = ns + "_" + metric_name
            else:
                if metric_name and _is_ascii_digit(metric_name[0]):
                    metric_name = "_" + metric_name
                result = metric_name
        if not result:
            raise TranslationError(f"normalization for metric {name!r} resulted in empty name")
        if result != name and set(result) == {"_"}:
            raise TranslationError(
                f"normalization for metric {name!r} resulted in invalid name {result!r}"
            )
        return result

    def _build_utf8(self, input_name: str, unit: str, metric_type: MetricType) -> str:
        name = input_name
        if self.namespace:
            name = self.namespace + "_" + name
        if not self.with_suffixes:
            return name
        trailing: list[str] = []
        if unit == "1" and metric_type == MetricType.GAUGE:
            name = _trim_suffix_and_delimiter(name, "ratio")
            trailing.append("_ratio")
        if metric_type == MetricType.MONOTONIC_COUNTER:
            name = _trim_suffix_and_delimiter(name, "total")
            trailing.append("_total")
        main, per = build_unit_suffixes(unit, self.legacy_unit_mapping)
        if per:
            name = _trim_suffix_and_delimiter(name, per)
            trailing.append("_" + per)
        if main and not name.endswith(main):
            name = name + "_" + main
        # Go defers run last-in-first-out.
        return name + "".join(reversed(trailing))


def _normalize_name(
    name: str, unit: str, metric_type: MetricType, namespace: str, legacy: bool
) -> str:
    tokens = _fields(name, lambda c: not _is_metric_char(c))
    main, per = build_unit_suffixes(unit, legacy)
    tokens = _add_unit_tokens(tokens, _clean_up_unit(main), _clean_up_unit(per))
    if metric_type == MetricType.MONOTONIC_COUNTER:
        tokens = [*_remove_item(tokens, "total"), "total"]
    if unit == "1" and metric_type == MetricType.GAUGE:
        tokens = [*_remove_item(tokens, "ratio"), "ratio"]
    if namespace:
        tokens = [namespace, *tokens]
    result = "_".join(tokens)
    if result and _is_ascii_digit(result[0]):
        result = "_" + result
    return result


@dataclass(frozen=True)
class UnitNamer:
    """Builds the Prometheus unit string (otlptranslator UnitNamer)."""

    utf8_allowed: bool = False
    legacy_unit_mapping: bool = False

    def build(self, unit: str) -> str:
        main, per = build_unit_suffixes(unit, self.legacy_unit_mapping)
        if not self.utf8_allowed:
            main, per = _clean_up_unit(main), _clean_up_unit(per)
        if main and per:
            u = main + "_" + per
        elif main:
            u = main
        else:
            u = per
        if u.startswith("_"):
            u = u[1:]
        if u.endswith("_"):
            u = u[:-1]
        return u


def _sanitize_label_name(name: str, preserve_multiple_underscores: bool) -> str:
    if preserve_multiple_underscores:
        return "".join(c if _is_label_char(c) else "_" for c in name)
    reserved = len(name) >= 4 and name.startswith("__") and name.endswith("__")
    if reserved:
        name = name[2:-2]
    out: list[str] = ["__"] if reserved else []
    prev_underscore = False
    for c in name:
        if _is_label_char(c):
            out.append(c)
            prev_underscore = False
        elif not prev_underscore:
            out.append("_")
            prev_underscore = True
    if reserved:
        out.append("__")
    return "".join(out)


@dataclass(frozen=True)
class LabelNamer:
    """Builds the Prometheus label name for an OTel attribute key (otlptranslator LabelNamer)."""

    utf8_allowed: bool = False
    underscore_sanitization: bool = False
    preserve_multiple_underscores: bool = False

    @classmethod
    def from_strategy(
        cls, strategy: Strategy, preserve_multiple_underscores: bool = True
    ) -> LabelNamer:
        """Namer for a strategy; Prometheus defaults to preserving multiple underscores."""
        return cls(
            utf8_allowed=not strategy.should_escape,
            preserve_multiple_underscores=preserve_multiple_underscores,
        )

    def build(self, label: str) -> str:
        if not label:
            raise TranslationError("label name is empty")
        if self.utf8_allowed:
            if set(label) == {"_"}:
                raise TranslationError(f"label name {label!r} contains only underscores")
            return label
        normalized = _sanitize_label_name(label, self.preserve_multiple_underscores)
        if _is_ascii_digit(normalized[0]):
            normalized = "key_" + normalized
        elif (
            self.underscore_sanitization
            and normalized.startswith("_")
            and not normalized.startswith("__")
        ):
            normalized = "key" + normalized
        if set(normalized) == {"_"}:
            raise TranslationError(
                f"normalization for label name {label!r} resulted in invalid name {normalized!r}"
            )
        return normalized
