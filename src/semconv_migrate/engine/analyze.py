"""Deterministic decision engine: find renamed metrics, labels and units in one expression."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace

from semconv_migrate.engine.models import Confidence, Edit, ExprResult, Finding, FindingKind, Seen
from semconv_migrate.kb.index import (
    KBIndex,
    SeriesMatch,
    label_name,
    prometheus_name,
    unit_factor,
)
from semconv_migrate.kb.models import Evidence, Rename, Verdict
from semconv_migrate.promql import ast
from semconv_migrate.promql.check import CheckError, parse_checked
from semconv_migrate.promql.lexer import encode_string
from semconv_migrate.translate.otlp import Strategy, TranslationError

# Functions whose output scales linearly with their (first vector) argument.
LINEAR_FUNCS = {
    "rate",
    "irate",
    "increase",
    "delta",
    "idelta",
    "deriv",
    "sum_over_time",
    "avg_over_time",
    "min_over_time",
    "max_over_time",
    "last_over_time",
    "abs",
    "sort",
    "sort_desc",
    "sort_by_label",
    "sort_by_label_desc",
    "label_replace",
    "label_join",
    "scalar",
    "predict_linear",
    "mad_over_time",
    "stddev_over_time",
    "first_over_time",
    "ts_of_max_over_time",
}
UNITLESS_FUNCS = {
    "count_over_time",
    "present_over_time",
    "changes",
    "resets",
    "absent",
    "absent_over_time",
    "timestamp",
    "time",
    "vector",
    "day_of_month",
    "day_of_week",
    "day_of_year",
    "days_in_month",
    "hour",
    "minute",
    "month",
    "year",
    "histogram_count",
    "histogram_fraction",
}
CLAMP_FUNCS = {"clamp", "clamp_min", "clamp_max"}
LABEL_ARG_FUNCS = {
    "label_replace": [3],
    "label_join": "rest3",
    "sort_by_label": "rest1",
    "sort_by_label_desc": "rest1",
}
ARITHMETIC = {"+", "-", "*", "/"}
COMPARISON = {"==", "!=", "<=", "<", ">=", ">"}


@dataclass(frozen=True)
class Bucket:
    """Histogram bucket counts whose quantiles scale by `factor`."""

    factor: float


@dataclass
class _Problem:
    text: str
    chain: list[Rename]


Scale = float | Bucket | None  # 1.0 unaffected, f scaled, None unknown


@dataclass
class _Sel:
    node: ast.Selector
    name: ast.Name | None
    name_value: StringLitName | None
    matches: list[SeriesMatch]
    strategy_escaped: bool | None
    factor: Scale = 1.0
    otel_names: set[str] = field(default_factory=set)


@dataclass
class StringLitName:
    """A metric name carried in a `__name__="..."` matcher value."""

    lit: ast.StringLit


@dataclass
class Options:
    transition_check: bool = True
    live_metrics: frozenset[str] | None = None  # series names the server has; None: unknown
    live_labels: frozenset[str] | None = None


SEEN_TEXT = {
    Seen.OLD: "; it is still sent only under the old name",
    Seen.BOTH: "; it is sent under both names",
}


def _seen(old: str, new: str, live: frozenset[str] | None) -> Seen | None:
    if live is None:
        return None
    if old in live:
        return Seen.BOTH if new in live else Seen.OLD
    return Seen.NEW if new in live else Seen.NEITHER


def _evidence(chain: list[Rename]) -> list[Evidence]:
    out: list[Evidence] = []
    for r in chain:
        out.extend(r.evidence)
    return out


def format_number(value: float) -> str:
    """Shortest stable PromQL rendering of a number."""
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    text = f"{value:.12g}"
    return text


class _Analyzer:
    def __init__(self, src: str, tree: ast.Node, index: KBIndex, options: Options) -> None:
        self.options = options
        self.src = src
        self.tree = tree
        self.index = index
        self.findings: list[Finding] = []
        self.label_map: dict[str, str] = {}
        self.sels: dict[int, _Sel] = {}
        self.result_scale: float | None = 1.0

    # -- identification ------------------------------------------------------------------
    def identify(self) -> None:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Selector):
                self.sels[id(node)] = self._identify(node)

    def _identify(self, sel: ast.Selector) -> _Sel:
        name_value: StringLitName | None = None
        metric: str | None = None
        if sel.name is not None and not sel.name.dynamic:
            metric = sel.name.value
        elif sel.name is None:
            for m in sel.matchers:
                if m.label.value == "__name__" and m.op == "=":
                    metric = m.value.value
                    name_value = StringLitName(m.value)
        matches = self.index.series.get(metric, []) if metric else []
        if (
            matches
            and any(m.strategy.should_escape for m in matches)
            and any(not m.strategy.should_escape for m in matches)
        ):
            escaped: bool | None = None if "." in (metric or "") else True
        elif matches:
            escaped = matches[0].strategy.should_escape
        else:
            escaped = None
        if metric and "." in metric and matches:
            escaped = False
        return _Sel(
            sel, sel.name, name_value, matches, escaped, otel_names={m.otel_name for m in matches}
        )

    # -- metric renames --------------------------------------------------------------------
    def metric_findings(self) -> None:
        for s in self.sels.values():
            if not s.matches:
                continue
            renamed = [m for m in s.matches if m.otel_name in self.index.metric_renames]
            if not renamed:
                continue
            self._metric_finding(s, renamed)

    def _metric_target(self, m: SeriesMatch) -> tuple[list[str], list[Rename]]:
        """Current name of a metric, or the newest one really sent: libraries can lag behind
        and use a name that has since been renamed again."""
        targets, chain = self.index.final_metric(m.otel_name)
        for n in range(len(chain), 0, -1) if self.options.live_metrics else ():
            r = chain[n - 1]
            variant = self.index.latest_variant(r.new[0]) if len(r.new) == 1 else None
            if r.verdict != Verdict.RENAMED or variant is None:
                continue
            try:
                base = prometheus_name(r.new[0], variant.unit, variant.instrument, m.strategy)
            except TranslationError:
                continue
            if self.options.live_metrics and base + m.suffix in self.options.live_metrics:
                return r.new, chain[:n]
        return targets, chain

    def _metric_finding(self, s: _Sel, matches: list[SeriesMatch]) -> None:
        old_text = self._metric_text(s)
        span = self._metric_span(s)
        assert span is not None
        outcomes: dict[str, list[tuple[SeriesMatch, list[Rename], float | None]]] = {}
        problems: list[str] = []
        chain_all: list[Rename] = []
        for m in matches:
            targets, chain = self._metric_target(m)
            chain_all.extend(r for r in chain if r not in chain_all)
            last = chain[-1]
            if last.verdict != Verdict.RENAMED or len(targets) != 1:
                problems.append(self._verdict_text(last, m.otel_name))
                continue
            target = targets[0]
            new_v = self.index.latest_variant(target)
            new_unit = new_v.unit if new_v else (last.new_unit or "")
            new_instr = new_v.instrument if new_v else (last.new_instrument or m.variant.instrument)
            if m.suffix and new_instr != "histogram":
                problems.append(f"{target} is no longer a histogram ({new_instr})")
                continue
            try:
                base = prometheus_name(target, new_unit, new_instr, m.strategy)
            except TranslationError as e:
                problems.append(str(e))
                continue
            factor = unit_factor(m.variant.unit, new_unit)
            outcomes.setdefault(base + m.suffix, []).append((m, chain, factor))
        evidence = _evidence(chain_all)
        ids = [r.id for r in chain_all]
        if problems and not outcomes:
            verdicts = {r.verdict for r in chain_all}
            kind = FindingKind.REMOVED if verdicts == {Verdict.REMOVED} else FindingKind.AMBIGUOUS
            self.findings.append(
                Finding(
                    kind=kind,
                    confidence=Confidence.MANUAL,
                    old=old_text,
                    start=span[0],
                    end=span[1],
                    message=f"`{old_text}` comes from a deprecated OTel metric: "
                    + "; ".join(sorted(set(problems))),
                    rename_ids=ids,
                    evidence=evidence,
                )
            )
            return
        if len(outcomes) != 1:
            self.findings.append(
                Finding(
                    kind=FindingKind.AMBIGUOUS,
                    confidence=Confidence.MANUAL,
                    old=old_text,
                    start=span[0],
                    end=span[1],
                    rename_ids=ids,
                    evidence=evidence,
                    message=f"`{old_text}` matches several OTel metrics with different new names: "
                    + ", ".join(sorted(outcomes)),
                )
            )
            return
        new_name, results = next(iter(outcomes.items()))
        factors = {f for _, _, f in results}
        old_units = sorted({m.variant.unit for m, _, _ in results})
        new_v = self.index.latest_variant(self._metric_target(results[0][0])[0][0])
        new_unit = new_v.unit if new_v else ""
        strategy = results[0][0].strategy
        s.factor = self._series_scale(
            results[0][0].suffix, factors, results[0][0].variant.instrument
        )
        confidence = Confidence.SAFE
        notes: list[str] = []
        if factors != {1.0}:
            confidence = Confidence.REVIEW
            if len(factors) == 1 and None not in factors:
                notes.append(
                    f"unit changes from {old_units[0]} to {new_unit}: values are "
                    f"multiplied by {format_number(next(iter(factors)) or 1)}"
                )
            else:
                notes.append(
                    f"unit changes ({', '.join(old_units)} -> {new_unit}); "
                    "the old unit cannot be determined from this name"
                )
        if problems:
            confidence = Confidence.REVIEW
            notes.append("other candidates: " + "; ".join(sorted(set(problems))))
        new_text = self._render_metric(s, new_name)
        msg = f"Metric `{old_text}` was renamed to `{new_name}`"
        if notes:
            msg += " (" + "; ".join(notes) + ")"
        seen = _seen(old_text, new_name, self.options.live_metrics)
        msg += SEEN_TEXT.get(seen, "") if seen else ""
        self.findings.append(
            Finding(
                kind=FindingKind.METRIC_RENAME,
                confidence=confidence,
                old=old_text,
                new=new_name,
                start=span[0],
                end=span[1],
                message=msg,
                rename_ids=ids,
                evidence=evidence,
                edits=[
                    Edit(start=span[0], end=span[1], old=self.src[span[0] : span[1]], new=new_text)
                ],
                strategy=strategy.value,
                seen=seen,
            )
        )

    @staticmethod
    def _series_scale(suffix: str, factors: set[float | None], instrument: str) -> Scale:
        if len(factors) != 1 or None in factors:
            return None if suffix not in ("_count",) else 1.0
        f = next(iter(factors))
        assert f is not None
        if suffix == "_count":
            return 1.0
        if suffix == "_bucket" or (suffix == "" and instrument == "histogram"):
            return Bucket(f)
        return f

    def _metric_text(self, s: _Sel) -> str:
        if s.name_value is not None:
            return s.name_value.lit.value
        assert s.name is not None
        return s.name.value

    def _metric_span(self, s: _Sel) -> tuple[int, int] | None:
        if s.name_value is not None:
            return s.name_value.lit.start, s.name_value.lit.end
        if s.name is not None:
            return s.name.start, s.name.end
        return None

    def _render_metric(self, s: _Sel, new_name: str) -> str:
        if s.name_value is not None:
            return encode_string(new_name, s.name_value.lit.text[0])
        assert s.name is not None
        if s.name.quoted:
            return encode_string(new_name, self.src[s.name.start])
        if not re.fullmatch(r"[A-Za-z_:][A-Za-z0-9_:]*", new_name):
            return encode_string(new_name)
        return new_name

    @staticmethod
    def _verdict_text(r: Rename, name: str) -> str:
        if r.verdict == Verdict.REMOVED:
            return f"{name} was removed with no replacement"
        if r.new:
            return f"{name} -> {' / '.join(r.new)} ({r.verdict.value})"
        return f"{name}: {r.note or r.verdict.value}"

    # -- labels ----------------------------------------------------------------------------
    def label_findings(self) -> None:
        for s in self.sels.values():
            if not s.matches:
                continue
            for m in s.node.all_matchers():
                self._label(m.label, [s])
                self._value(m, s)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Aggregate) and node.grouping:
                sels = self._subtree_sels(node.expr)
                for label in node.grouping:
                    self._label(label, sels)
            elif isinstance(node, ast.Binary) and node.matching is not None:
                sels = self._subtree_sels(node.lhs) + self._subtree_sels(node.rhs)
                for label in [*node.matching.labels, *node.matching.include]:
                    self._label(label, sels)
            elif isinstance(node, ast.Call) and node.func in LABEL_ARG_FUNCS and node.args:
                spec = LABEL_ARG_FUNCS[node.func]
                idx: Sequence[int] = (
                    spec if isinstance(spec, list) else range(int(str(spec)[4:]), len(node.args))
                )
                sels = self._subtree_sels(node.args[0])
                for i in idx:
                    if i < len(node.args) and isinstance(node.args[i], ast.StringLit):
                        lit = node.args[i]
                        assert isinstance(lit, ast.StringLit)
                        self._label_lit(lit, sels)

    def _subtree_sels(self, node: ast.Node) -> list[_Sel]:
        return [self.sels[id(n)] for n in ast.walk(node) if isinstance(n, ast.Selector)]

    def _attribute_target(
        self, attr: str, metric: str | None, strategy: Strategy
    ) -> tuple[list[str], list[Rename]]:
        """Like `_metric_target`, for an attribute."""
        targets, chain = self.index.final_attribute(attr, metric)
        for n in range(len(chain), 0, -1) if self.options.live_labels else ():
            r = chain[n - 1]
            if r.verdict != Verdict.RENAMED or len(r.new) != 1:
                continue
            try:
                label = label_name(r.new[0], strategy)
            except TranslationError:
                continue
            if self.options.live_labels and label in self.options.live_labels:
                return r.new, chain[:n]
        return targets, chain

    def _label_targets(
        self, label: str, sels: list[_Sel]
    ) -> tuple[str, list[Rename]] | _Problem | None:
        """New label for `label` in the context of `sels`, a problem description, or None."""
        if not sels or any(not s.matches for s in sels):
            return None
        escapes = {s.strategy_escaped for s in sels}
        if len(escapes) != 1 or None in escapes:
            return None
        escaped = escapes.pop()
        candidates = [
            (attr, st)
            for attr, st in self.index.attribute_labels.get(label, [])
            if st.should_escape == escaped
        ]
        if not escaped:
            candidates = [(a, st) for a, st in candidates if a == label]
        results: dict[str, list[Rename]] = {}
        problems: list[str] = []
        seen: list[Rename] = []
        metrics = set().union(*(s.otel_names for s in sels))
        for attr, strategy in candidates:
            metric_list: list[str | None] = [*sorted(metrics)] or [None]
            for metric in metric_list:
                targets, chain = self._attribute_target(attr, metric, strategy)
                if not chain:
                    continue
                seen.extend(r for r in chain if r not in seen)
                last = chain[-1]
                if last.verdict != Verdict.RENAMED or len(targets) != 1:
                    problems.append(self._verdict_text(last, attr))
                    continue
                try:
                    new_label = label_name(targets[0], strategy)
                except TranslationError:
                    continue
                if new_label != label:
                    results.setdefault(new_label, chain)
        if len(results) == 1 and not problems:
            new_label, chain = next(iter(results.items()))
            return new_label, chain
        if results or problems:
            text = "; ".join(sorted(set(problems)) + [f"-> {r}" for r in sorted(results)])
            return _Problem(text, seen)
        return None

    def _label(self, name: ast.Name, sels: list[_Sel]) -> None:
        if name.dynamic or name.value in ("__name__", "le", "job", "instance"):
            return
        outcome = self._label_targets(name.value, sels)
        if outcome is None:
            return
        if isinstance(outcome, _Problem):
            self.findings.append(
                Finding(
                    kind=FindingKind.AMBIGUOUS,
                    confidence=Confidence.MANUAL,
                    old=name.value,
                    start=name.start,
                    end=name.end,
                    message=f"Label `{name.value}` comes from a deprecated attribute: "
                    + outcome.text,
                    rename_ids=[r.id for r in outcome.chain],
                    evidence=_evidence(outcome.chain),
                )
            )
            return
        new_label, chain = outcome
        text = encode_string(new_label, self.src[name.start]) if name.quoted else new_label
        if not name.quoted and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", new_label):
            text = encode_string(new_label)
        self.label_map[name.value] = new_label
        seen = _seen(name.value, new_label, self.options.live_labels)
        self.findings.append(
            Finding(
                kind=FindingKind.LABEL_RENAME,
                confidence=Confidence.SAFE,
                old=name.value,
                new=new_label,
                start=name.start,
                end=name.end,
                message=f"Label `{name.value}` was renamed to `{new_label}`"
                + (SEEN_TEXT.get(seen, "") if seen else ""),
                seen=seen,
                rename_ids=[r.id for r in chain],
                evidence=_evidence(chain),
                edits=[
                    Edit(
                        start=name.start,
                        end=name.end,
                        old=self.src[name.start : name.end],
                        new=text,
                    )
                ],
            )
        )

    def _label_lit(self, lit: ast.StringLit, sels: list[_Sel]) -> None:
        name = ast.Name(lit.start, lit.end, lit.value, quoted=True)
        self._label(name, sels)

    def _value(self, m: ast.Matcher, s: _Sel) -> None:
        label = self.label_map.get(m.label.value, m.label.value)
        for attr, _strategy in self.index.attribute_labels.get(label, []):
            if s.strategy_escaped is False and attr != label:
                continue
            values = m.value.value.split("|") if m.op in ("=~", "!~") else [m.value.value]
            hits = [
                (v, self.index.value_renames[(attr, v)])
                for v in values
                if (attr, v) in self.index.value_renames
            ]
            if not hits:
                continue
            new_values = [
                self.index.value_renames[(attr, v)].new[0]
                if (attr, v) in self.index.value_renames
                else v
                for v in values
            ]
            new_value = "|".join(new_values)
            plain = m.op in ("=", "!=") or all(re.fullmatch(r"[\w.-]+", v) for v in values)
            chain = [r for _, r in hits]
            self.findings.append(
                Finding(
                    kind=FindingKind.LABEL_VALUE_CHANGE,
                    confidence=Confidence.SAFE if plain else Confidence.MANUAL,
                    old=m.value.value,
                    new=new_value,
                    start=m.value.start,
                    end=m.value.end,
                    message=f"Value `{m.value.value}` of `{attr}` changed to `{new_value}`",
                    rename_ids=[r.id for r in chain],
                    evidence=_evidence(chain),
                    edits=[
                        Edit(
                            start=m.value.start,
                            end=m.value.end,
                            old=m.value.text,
                            new=encode_string(new_value, m.value.text[0]),
                        )
                    ]
                    if plain
                    else [],
                )
            )
            return

    def name_regex_findings(self) -> None:
        for s in self.sels.values():
            for m in s.node.all_matchers():
                if m.label.value != "__name__" or m.op not in ("=~", "!~"):
                    continue
                try:
                    pattern = re.compile(f"^(?:{m.value.value})$")
                except re.error:
                    continue
                hits: list[str] = []
                chains: list[Rename] = []
                for name, matches in self.index.series.items():
                    for x in matches:
                        if x.otel_name not in self.index.metric_renames:
                            continue
                        new, chain = self._new_series(x)
                        old_hit = pattern.match(name) is not None
                        if new is None and not (old_hit and m.op == "=~"):
                            continue
                        if new is not None and (pattern.match(new) is not None) == old_hit:
                            continue
                        hits.append(name)
                        chains.extend(r for r in chain if r not in chains)
                        break
                hits.sort()
                if hits:
                    self.findings.append(
                        Finding(
                            kind=FindingKind.AMBIGUOUS,
                            confidence=Confidence.MANUAL,
                            old=m.value.value,
                            start=m.value.start,
                            end=m.value.end,
                            message=f"`__name__` regex `{m.value.value}` selects other series "
                            "after these renames: "
                            + ", ".join(hits[:5])
                            + ("..." if len(hits) > 5 else ""),
                            rename_ids=[r.id for r in chains[:10]],
                            evidence=_evidence(chains[:10]),
                        )
                    )

    def _new_series(self, x: SeriesMatch) -> tuple[str | None, list[Rename]]:
        """Series name `x` becomes after renames (same strategy and suffix), if one-to-one."""
        targets, chain = self.index.final_metric(x.otel_name)
        if not chain or chain[-1].verdict != Verdict.RENAMED or len(targets) != 1:
            return None, chain
        variant = self.index.latest_variant(targets[0])
        if variant is None:
            return None, chain
        try:
            base = prometheus_name(targets[0], variant.unit, variant.instrument, x.strategy)
        except TranslationError:
            return None, chain
        return base + x.suffix, chain

    # -- units and thresholds --------------------------------------------------------------
    def scale(self, node: ast.Node) -> Scale:
        if isinstance(node, ast.Selector):
            return self.sels[id(node)].factor
        if isinstance(node, ast.MatrixSelector):
            return self.scale(node.selector)
        if isinstance(node, ast.Subquery | ast.Paren | ast.Unary):
            return self.scale(node.expr)
        if isinstance(node, ast.NumberLit | ast.StringLit | ast.GrafanaVar):
            return 1.0
        if isinstance(node, ast.Call):
            return self._call_scale(node)
        if isinstance(node, ast.Aggregate):
            inner = self.scale(node.expr)
            if node.op in ("count", "group", "count_values"):
                return 1.0
            if node.op == "stdvar" and inner != 1.0:
                return None
            return inner
        if isinstance(node, ast.Binary):
            return self._binary_scale(node)
        return None

    def _call_scale(self, node: ast.Call) -> Scale:
        vec = [a for a in node.args if not isinstance(a, ast.StringLit)]
        if node.func == "histogram_quantile" and len(node.args) == 2:
            inner = self.scale(node.args[1])
            if isinstance(inner, Bucket):
                return inner.factor
            return 1.0 if inner == 1.0 else None
        if node.func in ("histogram_sum", "histogram_avg") and node.args:
            inner = self.scale(node.args[0])
            return inner.factor if isinstance(inner, Bucket) else inner
        if node.func == "histogram_fraction" and len(node.args) == 3:
            inner = self.scale(node.args[2])
            if isinstance(inner, Bucket) and inner.factor != 1.0:
                for bound in node.args[:2]:
                    self._scale_constant(bound, inner.factor, node)
            return 1.0
        if node.func in UNITLESS_FUNCS:
            return 1.0
        if node.func in CLAMP_FUNCS and node.args:
            inner = self.scale(node.args[0])
            if isinstance(inner, float) and inner != 1.0:
                for bound in node.args[1:]:
                    self._scale_constant(bound, inner, node)
            return inner
        if node.func in ("quantile_over_time",) and len(node.args) == 2:
            return self.scale(node.args[1])
        if node.func in LINEAR_FUNCS and vec:
            return self.scale(vec[0])
        affected = [self.scale(a) for a in node.args]
        return 1.0 if all(a == 1.0 for a in affected) else None

    def _binary_scale(self, node: ast.Binary) -> Scale:
        ls, rs = self.scale(node.lhs), self.scale(node.rhs)
        op = node.op
        lconst, rconst = self._is_constant(node.lhs), self._is_constant(node.rhs)
        if op in ("and", "unless"):
            return ls
        if op == "or":
            return ls if ls == rs else None
        if op in COMPARISON or op in ("+", "-"):
            for const, other, other_scale in ((rconst, node.lhs, ls), (lconst, node.rhs, rs)):
                if const and isinstance(other_scale, float) and other_scale != 1.0:
                    side = node.rhs if other is node.lhs else node.lhs
                    self._scale_constant(side, other_scale, node)
                    return 1.0 if (op in COMPARISON and node.return_bool) else other_scale
                if const and (other_scale is None or isinstance(other_scale, Bucket)):
                    self._manual_threshold(node)
                    return None
            if op in COMPARISON and node.return_bool:
                return 1.0 if ls == rs else None
            return ls if ls == rs else None
        if op in ("*", "/"):
            for const, other_scale, side in ((rconst, ls, node.rhs), (lconst, rs, node.lhs)):
                if not const:
                    continue
                if isinstance(other_scale, Bucket):
                    return other_scale  # scaling bucket counts leaves quantiles unchanged
                if isinstance(other_scale, float) and other_scale != 1.0:
                    # Rescale the constant so the expression returns the same values as before:
                    # x*c -> c/f, x/c and c/x -> c*f.
                    factor = 1 / other_scale if op == "*" else other_scale
                    self._scale_constant(side, factor, node)
                    return 1.0
            if isinstance(ls, float) and isinstance(rs, float):
                return ls * rs if op == "*" else ls / rs
            return None
        return 1.0 if ls == 1.0 and rs == 1.0 else None

    def _is_constant(self, node: ast.Node) -> bool:
        return not any(isinstance(n, ast.Selector) for n in ast.walk(node))

    def _literal(self, node: ast.Node) -> tuple[ast.NumberLit, bool] | None:
        neg = False
        while isinstance(node, ast.Paren | ast.Unary):
            if isinstance(node, ast.Unary):
                neg = not neg
            node = node.expr
        if isinstance(node, ast.NumberLit) and not node.gvar:
            return node, neg
        return None

    def _scale_constant(self, node: ast.Node, factor: float, context: ast.Node) -> None:
        lit = self._literal(node)
        if lit is None:
            self._manual_threshold(context)
            return
        number, _neg = lit
        new_value = number.value * factor
        new_text = format_number(new_value)
        if new_text == number.text:
            return
        self.findings.append(
            Finding(
                kind=FindingKind.UNIT_CHANGE,
                confidence=Confidence.REVIEW,
                old=number.text,
                new=new_text,
                start=number.start,
                end=number.end,
                message=f"Constant `{number.text}` becomes `{new_text}` so the query keeps "
                f"returning the same values: the metric's unit changed (x{format_number(factor)})",
                evidence=self._unit_evidence(),
                edits=[Edit(start=number.start, end=number.end, old=number.text, new=new_text)],
            )
        )

    def _manual_threshold(self, context: ast.Node) -> None:
        text = self.src[context.start : context.end]
        if any(
            f.kind == FindingKind.UNIT_CHANGE and f.start == context.start for f in self.findings
        ):
            return
        self.findings.append(
            Finding(
                kind=FindingKind.UNIT_CHANGE,
                confidence=Confidence.MANUAL,
                old=text,
                start=context.start,
                end=context.end,
                message="A renamed metric changed unit, but the scaling of this comparison or "
                "constant cannot be determined automatically; review it by hand",
                evidence=self._unit_evidence(),
            )
        )

    def _unit_evidence(self) -> list[Evidence]:
        out: list[Evidence] = []
        for f in self.findings:
            if f.kind == FindingKind.METRIC_RENAME and f.confidence == Confidence.REVIEW:
                out.extend(e for e in f.evidence if "Unit" in e.text or "unit" in e.text)
        return out

    def bucket_label_findings(self) -> None:
        for s in self.sels.values():
            if not isinstance(s.factor, Bucket) or s.factor.factor == 1.0:
                continue
            for m in s.node.all_matchers():
                if m.label.value == "le":
                    self.findings.append(
                        Finding(
                            kind=FindingKind.UNIT_CHANGE,
                            confidence=Confidence.MANUAL,
                            old=m.value.value,
                            start=m.start,
                            end=m.end,
                            message="Bucket boundary `le` refers to the old unit and the new "
                            "metric uses other bucket boundaries; choose a new boundary by hand",
                            evidence=self._unit_evidence(),
                        )
                    )

    def run(self) -> None:
        self.identify()
        self.metric_findings()
        self.label_findings()
        self.name_regex_findings()
        top = self.scale(self.tree)
        self.result_scale = top if isinstance(top, float) else None
        self.bucket_label_findings()


def _all_edits(findings: list[Finding]) -> Iterator[Edit]:
    for f in findings:
        yield from f.edits


def apply_edits(src: str, edits: list[Edit]) -> str:
    """Apply non-overlapping edits to `src`."""
    out = src
    last = len(src) + 1
    for e in sorted(edits, key=lambda e: e.start, reverse=True):
        if e.end > last:
            raise ValueError("overlapping edits")
        out = out[: e.start] + e.new + out[e.end :]
        last = e.start
    return out


def transition_query(body: str, edits: list[Edit], scale: float | None) -> str | None:
    """`(old) or (new)`, with the new half converted back to the old unit when the fixes multiply
    its values by `scale`. None if the scale is unknown: the halves could differ in unit."""
    if scale is None or scale == 0:
        return None
    new = apply_edits(body, edits)
    if scale != 1.0:
        new = f"({new}) * {format_number(1 / scale)}"
    return f"({body}) or ({new})"


def _is_transition(src: str, tree: ast.Node, index: KBIndex, options: Options) -> bool:
    """True for `(old) or (new)` produced by --transition, so fixes stay idempotent."""
    if not (isinstance(tree, ast.Binary) and tree.op == "or" and tree.matching is None):
        return False
    if not (isinstance(tree.lhs, ast.Paren) and isinstance(tree.rhs, ast.Paren)):
        return False
    inner_l = src[tree.lhs.expr.start : tree.lhs.expr.end]
    inner_r = src[tree.rhs.expr.start : tree.rhs.expr.end]
    try:
        sub = analyze(inner_l, index, replace(options, transition_check=False))
    except RecursionError:
        return False
    if not sub.findings:
        return False
    for levels in ({Confidence.SAFE}, {Confidence.SAFE, Confidence.REVIEW}):
        edits = [e for f in sub.findings if f.confidence in levels for e in f.edits]
        if not edits:
            continue
        if apply_edits(inner_l, edits) == inner_r:
            return True
        if transition_query(inner_l, edits, sub.result_scale) == src.strip():
            return True
    return False


def analyze(src: str, index: KBIndex, options: Options | None = None) -> ExprResult:
    """Analyse one PromQL expression (Grafana variables allowed)."""
    options = options or Options()
    try:
        parsed = parse_checked(src)
    except CheckError as e:
        return ExprResult(expr=src, error=str(e))
    if options.transition_check and _is_transition(src, parsed.tree, index, options):
        return ExprResult(expr=src, transitioned=True)
    a = _Analyzer(src, parsed.tree, index, options)
    a.run()
    findings = sorted(a.findings, key=lambda f: (f.start, f.kind))
    return ExprResult(
        expr=src, findings=findings, label_map=a.label_map, result_scale=a.result_scale
    )


__all__ = ["Options", "Strategy", "analyze", "apply_edits", "format_number", "transition_query"]
