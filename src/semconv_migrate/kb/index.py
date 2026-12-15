"""Lookup structures over the knowledge base: Prometheus names back to OTel metrics, and renames."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from importlib import resources
from pathlib import Path

from semconv_migrate.kb.models import KnowledgeBase, MetricVariant, Rename, RenameKind, Verdict
from semconv_migrate.translate.otlp import (
    LabelNamer,
    MetricNamer,
    MetricType,
    Strategy,
    TranslationError,
)

INSTRUMENT_TYPES = {
    "counter": MetricType.MONOTONIC_COUNTER,
    "updowncounter": MetricType.NON_MONOTONIC_COUNTER,
    "gauge": MetricType.GAUGE,
    "histogram": MetricType.HISTOGRAM,
}
HISTOGRAM_SUFFIXES = ("_bucket", "_sum", "_count")

# Scale of each unit relative to its base unit, for converting thresholds.
UNIT_SCALES: dict[str, tuple[str, float]] = {
    "ns": ("time", 1e-9), "us": ("time", 1e-6), "ms": ("time", 1e-3), "s": ("time", 1.0),
    "min": ("time", 60.0), "h": ("time", 3600.0), "d": ("time", 86400.0),
    "By": ("bytes", 1.0), "kBy": ("bytes", 1e3), "KBy": ("bytes", 1e3), "MBy": ("bytes", 1e6),
    "GBy": ("bytes", 1e9), "TBy": ("bytes", 1e12), "KiBy": ("bytes", 1024.0),
    "MiBy": ("bytes", 1024.0**2), "GiBy": ("bytes", 1024.0**3), "TiBy": ("bytes", 1024.0**4),
    "1": ("ratio", 1.0), "%": ("ratio", 0.01),
}  # fmt: skip


def unit_factor(old_unit: str, new_unit: str) -> float | None:
    """Multiply an old-unit value by this to express it in the new unit; None if incompatible."""
    if old_unit == new_unit:
        return 1.0
    a, b = UNIT_SCALES.get(old_unit), UNIT_SCALES.get(new_unit)
    if a is None or b is None or a[0] != b[0]:
        return None
    return a[1] / b[1]


@dataclass(frozen=True)
class SeriesMatch:
    """A Prometheus series name identified as an OTel metric under a translation strategy."""

    otel_name: str
    variant: MetricVariant
    strategy: Strategy
    suffix: str  # "", "_bucket", "_sum" or "_count"


def metric_type(instrument: str, unit: str) -> MetricType:
    return INSTRUMENT_TYPES.get(instrument, MetricType.UNKNOWN)


def prometheus_name(name: str, unit: str, instrument: str, strategy: Strategy) -> str:
    """Base Prometheus metric name for an OTel metric under `strategy`."""
    return MetricNamer.from_strategy(strategy).build(name, unit, metric_type(instrument, unit))


def label_name(attribute: str, strategy: Strategy) -> str:
    return LabelNamer.from_strategy(strategy).build(attribute)


def merge(base: KnowledgeBase, extras: Sequence[KnowledgeBase]) -> KnowledgeBase:
    """Add internal registries to a knowledge base. On the same metric or rename id, the later
    knowledge base wins, so an internal registry can override upstream data."""
    metrics = dict(base.metrics)
    attributes = dict(base.attributes)
    renames = {r.id: r for r in base.renames}
    for extra in extras:
        metrics.update(extra.metrics)
        attributes.update(extra.attributes)
        for r in extra.renames:
            renames.pop(r.id, None)
            renames[r.id] = r
    return base.model_copy(
        update={"metrics": metrics, "attributes": attributes, "renames": list(renames.values())}
    )


def _label(kb: KnowledgeBase) -> str:
    name = kb.name or kb.semconv_repository.rstrip("/").rsplit("/", 1)[-1]
    return f"{name} {kb.latest_release}" if name else kb.latest_release


class KBIndex:
    """Indexes a KnowledgeBase (plus any internal registries merged into it) for the engine."""

    def __init__(self, kb: KnowledgeBase, extras: Sequence[KnowledgeBase] = ()) -> None:
        self.label = " + ".join([kb.latest_release, *(_label(e) for e in extras)])
        kb = merge(kb, extras) if extras else kb
        self.kb = kb
        self.metric_renames: dict[str, Rename] = {}
        self.attr_renames: dict[str, Rename] = {}
        self.scoped_attr_renames: dict[str, list[Rename]] = {}
        self.value_renames: dict[tuple[str, str], Rename] = {}
        for r in kb.renames:
            if r.verdict == Verdict.MOVED:
                continue
            if r.kind == RenameKind.METRIC:
                self.metric_renames[r.old] = r
            elif r.kind == RenameKind.ATTRIBUTE:
                if r.scope_metrics:
                    self.scoped_attr_renames.setdefault(r.old, []).append(r)
                else:
                    self.attr_renames[r.old] = r
            elif r.attribute is not None:
                self.value_renames[(r.attribute, r.old)] = r
        self.series: dict[str, list[SeriesMatch]] = {}
        for name, variants in kb.metrics.items():
            for variant in variants:
                for strategy in Strategy:
                    try:
                        base = prometheus_name(name, variant.unit, variant.instrument, strategy)
                    except TranslationError:
                        continue
                    suffixes = (
                        ("", *HISTOGRAM_SUFFIXES) if variant.instrument == "histogram" else ("",)
                    )
                    for suffix in suffixes:
                        match = SeriesMatch(name, variant, strategy, suffix)
                        bucket = self.series.setdefault(base + suffix, [])
                        if match not in bucket:
                            bucket.append(match)
        self.attribute_labels: dict[str, list[tuple[str, Strategy]]] = {}
        for attr in [*kb.attributes, *self.attr_renames, *self.scoped_attr_renames]:
            for strategy in Strategy:
                try:
                    label = label_name(attr, strategy)
                except TranslationError:
                    continue
                entry = (attr, strategy)
                bucket2 = self.attribute_labels.setdefault(label, [])
                if entry not in bucket2:
                    bucket2.append(entry)

    def final_metric(self, name: str) -> tuple[list[str], list[Rename]]:
        """Follow one-to-one metric renames to the current name; return (targets, chain)."""
        chain: list[Rename] = []
        current = name
        seen = {name}
        while current in self.metric_renames:
            r = self.metric_renames[current]
            chain.append(r)
            if r.verdict != Verdict.RENAMED or len(r.new) != 1:
                return r.new, chain
            current = r.new[0]
            if current in seen:
                break
            seen.add(current)
        return [current], chain

    def final_attribute(self, attr: str, metric: str | None) -> tuple[list[str], list[Rename]]:
        """Follow attribute renames (scoped to `metric` first) to the current attribute name."""
        chain: list[Rename] = []
        current = attr
        seen = {attr}
        while True:
            r = None
            if metric is not None:
                for cand in self.scoped_attr_renames.get(current, []):
                    if metric in cand.scope_metrics:
                        r = cand
                        break
            if r is None:
                r = self.attr_renames.get(current)
            if r is None:
                return [current], chain
            chain.append(r)
            if r.verdict != Verdict.RENAMED or len(r.new) != 1:
                return r.new, chain
            current = r.new[0]
            if current in seen:
                return [current], chain
            seen.add(current)

    def latest_variant(self, name: str) -> MetricVariant | None:
        variants = self.kb.metrics.get(name)
        return variants[-1] if variants else None


DATA_FILE = "kb.json"


@cache
def load_default() -> KBIndex:
    """The knowledge base bundled with the package."""
    text = resources.files("semconv_migrate.data").joinpath(DATA_FILE).read_text("utf-8")
    return KBIndex(KnowledgeBase.model_validate(json.loads(text)))


def read(path: Path) -> KnowledgeBase:
    return KnowledgeBase.model_validate_json(path.read_text(encoding="utf-8"))


def load(path: Path) -> KBIndex:
    return KBIndex(read(path))


def load_with(base: Path | None, extras: Sequence[Path] = ()) -> KBIndex:
    """The bundled (or given) knowledge base with internal registries merged in."""
    if not extras:
        return load(base) if base else load_default()
    kb = read(base) if base else load_default().kb
    return KBIndex(kb, [read(p) for p in extras])
