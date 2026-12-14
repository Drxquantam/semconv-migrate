"""Cross-check our span-aware parse against the reference `promql-parser` AST.

An expression is only trusted for rewriting when both parsers agree on its structure.
Grafana variables are masked with neutral placeholders before the reference parse.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

import promql_parser

from semconv_migrate.promql import ast
from semconv_migrate.promql.parser import ParseError, parse

Canon = tuple[Any, ...] | str | float | None


class CheckError(ValueError):
    """Our parse and the reference parse disagree, or the reference parser rejects the input."""


@dataclass(frozen=True)
class Parsed:
    """A checked expression: the original source and its span-annotated tree."""

    src: str
    tree: ast.Node
    has_grafana_vars: bool


_GVAR_RE = re.compile(r"\$\{[^}\s]+\}|\$__\w+|\$\w+|\[\[\w+(?::\w+)?\]\]")


def mask_grafana(src: str, tree: ast.Node) -> str:
    """Replace Grafana variables with placeholders the reference parser accepts."""
    edits: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.GrafanaVar):
            edits.append((node.start, node.end, "1"))
        for dur in _durations(node):
            if dur.seconds is None:
                edits.append((dur.start, dur.end, "5m"))
        if isinstance(node, ast.Call) and _GVAR_RE.search(node.func):
            edits.append((node.start, node.start + len(node.func), _func_placeholder(node)))
        grouped = {id(n) for n in _group_names(node)}
        for name in _names(node):
            if name.dynamic:
                text = _GVAR_RE.sub("gvar", name.value)
                before = src[: name.start].rstrip()
                if id(name) in grouped and before and before[-1] not in "(,":
                    text = ", " + text
                edits.append((name.start, name.end, text))
    out = src
    for start, end, text in sorted(edits, reverse=True):
        out = out[:start] + text + out[end:]
    return out


def _func_placeholder(call: ast.Call) -> str:
    """A real function with the same shape as a call through a Grafana variable."""
    if len(call.args) == 1 and isinstance(call.args[0], ast.MatrixSelector):
        return "rate"
    if len(call.args) == 1:
        return "abs"
    return "vector"


def _group_names(node: ast.Node) -> list[ast.Name]:
    if isinstance(node, ast.Aggregate) and node.grouping:
        return list(node.grouping)
    if isinstance(node, ast.Binary) and node.matching:
        return [*node.matching.labels, *node.matching.include]
    return []


def _durations(node: ast.Node) -> list[ast.Duration]:
    out: list[ast.Duration] = []
    for attr in ("range", "step", "offset"):
        val = getattr(node, attr, None)
        if isinstance(val, ast.Duration):
            out.append(val)
    return out


def _names(node: ast.Node) -> list[ast.Name]:
    out: list[ast.Name] = []
    if isinstance(node, ast.Selector):
        if node.name is not None:
            out.append(node.name)
        out.extend(m.label for m in node.all_matchers())
    elif isinstance(node, ast.Aggregate) and node.grouping:
        out.extend(node.grouping)
    elif isinstance(node, ast.Binary) and node.matching:
        out.extend(node.matching.labels)
        out.extend(node.matching.include)
    return out


def _num(v: float) -> Canon:
    if math.isnan(v):
        return "nan"
    return repr(float(v))


def _secs(td: Any) -> Canon:
    return None if td is None else _num(td.total_seconds())


def _at_ref(at: Any) -> Canon:
    if at is None:
        return None
    kind = str(at.type).rsplit(".", 1)[-1].lower()
    if kind == "at":
        return ("at", _num(at.at.timestamp()))
    return (kind,)


def _matchers_ref(name: str | None, groups: list[list[tuple[str, str, str]]]) -> Canon:
    if name is None:
        for g in groups[:1]:
            for m in g:
                if m[0] == "__name__" and m[1] == "=":
                    name = m[2]
                    g.remove(m)
                    break
    return (name, tuple(tuple(sorted(g)) for g in groups))


_OPS = {"Equal": "=", "NotEqual": "!=", "Re": "=~", "NotRe": "!~"}


def canon_reference(node: Any) -> Canon:
    """Canonical form of a `promql_parser` node."""
    t = type(node).__name__
    if t == "NumberLiteral":
        return ("num", _num(node.val))
    if t == "StringLiteral":
        return ("str", node.val)
    if t == "VectorSelector":
        ms = node.matchers
        groups = [[(m.name, _OPS[str(m.op).rsplit(".", 1)[-1]], m.value) for m in ms.matchers]]
        groups += [
            [(m.name, _OPS[str(m.op).rsplit(".", 1)[-1]], m.value) for m in g]
            for g in ms.or_matchers
        ]
        if not groups[0] and len(groups) > 1:
            groups = groups[1:]
        return ("sel", _matchers_ref(node.name, groups), _secs(node.offset), _at_ref(node.at))
    if t == "MatrixSelector":
        return ("matrix", canon_reference(node.vector_selector), _secs(node.range))
    if t == "SubqueryExpr":
        return (
            "subq", canon_reference(node.expr), _secs(node.range), _secs(node.step),
            _secs(node.offset), _at_ref(node.at),
        )  # fmt: skip
    if t == "ParenExpr":
        return ("paren", canon_reference(node.expr))
    if t == "UnaryExpr":
        return ("neg", canon_reference(node.expr))
    if t == "Call":
        return ("call", node.func.name, tuple(canon_reference(a) for a in node.args))
    if t == "AggregateExpr":
        mod = node.modifier
        grouping: Canon = None
        if mod is not None:
            agg_kind = str(mod.type).rsplit(".", 1)[-1].lower()
            grouping = (agg_kind, tuple(mod.labels))
        param = None if node.param is None else canon_reference(node.param)
        return ("agg", str(node.op).lower(), grouping, param, canon_reference(node.expr))
    if t == "BinaryExpr":
        mod = node.modifier
        matching: Canon = None
        ret_bool = False
        if mod is not None:
            ret_bool = bool(mod.return_bool)
            card = str(mod.card).rsplit(".", 1)[-1]
            group = {"ManyToOne": "left", "OneToMany": "right"}.get(card)
            kind: str | None = None
            labels: tuple[str, ...] = ()
            if mod.matching is not None:
                mk = str(mod.matching.type).rsplit(".", 1)[-1]
                kind = "on" if mk == "Include" else "ignoring"
                labels = tuple(mod.matching.labels)
            include = tuple(mod.group_labels or ())
            if kind is not None or group is not None:
                matching = (kind, labels, group, include)
        return (
            "bin", str(node.op).lower(), ret_bool, matching,
            canon_reference(node.lhs), canon_reference(node.rhs),
        )  # fmt: skip
    raise CheckError(f"unsupported reference node {t}")


def canon_ours(node: ast.Node) -> Canon:
    """Canonical form of our tree, comparable with `canon_reference`."""
    if isinstance(node, ast.NumberLit):
        return ("num", _num(node.value))
    if isinstance(node, ast.StringLit):
        return ("str", node.value)
    if isinstance(node, ast.Selector):
        groups = [[(m.label.value, m.op, m.value.value) for m in node.matchers]]
        groups += [[(m.label.value, m.op, m.value.value) for m in g] for g in node.or_groups]
        name = node.name.value if node.name is not None else None
        return ("sel", _matchers_ref(name, groups), _dur(node.offset), _at_ours(node.at))
    if isinstance(node, ast.MatrixSelector):
        sel = node.selector
        inner = canon_ours(sel)
        assert isinstance(inner, tuple)
        inner = (inner[0], inner[1], _dur(node.offset), _at_ours(node.at))
        return ("matrix", inner, _dur(node.range))
    if isinstance(node, ast.Subquery):
        return (
            "subq", canon_ours(node.expr), _dur(node.range), _dur(node.step),
            _dur(node.offset), _at_ours(node.at),
        )  # fmt: skip
    if isinstance(node, ast.Paren):
        return ("paren", canon_ours(node.expr))
    if isinstance(node, ast.Unary):
        inner = canon_ours(node.expr)
        if isinstance(inner, tuple) and inner[0] == "num":
            v = inner[1]
            return ("num", "nan" if v == "nan" else _num(-float(str(v))))
        return ("neg", inner)
    if isinstance(node, ast.Call):
        return ("call", node.func, tuple(canon_ours(a) for a in node.args))
    if isinstance(node, ast.Aggregate):
        grouping: Canon = None
        if node.grouping is not None:
            grouping = ("without" if node.without else "by", tuple(n.value for n in node.grouping))
        param = None if node.param is None else canon_ours(node.param)
        return ("agg", node.op, grouping, param, canon_ours(node.expr))
    if isinstance(node, ast.Binary):
        matching: Canon = None
        m = node.matching
        if m is not None:
            matching = (
                m.kind,
                tuple(n.value for n in m.labels),
                m.group,
                tuple(n.value for n in m.include),
            )
        return ("bin", node.op, node.return_bool, matching, canon_ours(node.lhs),
                canon_ours(node.rhs))  # fmt: skip
    raise CheckError(f"cannot canonicalise {type(node).__name__}")


def _dur(d: ast.Duration | None) -> Canon:
    if d is None or d.seconds is None:
        return None
    return _num(d.seconds)


def _at_ours(at: ast.At | None) -> Canon:
    if at is None:
        return None
    if at.kind == "at":
        assert at.value is not None
        return ("at", _num(at.value))
    return (at.kind,)


def parse_checked(src: str) -> Parsed:
    """Parse `src` and confirm the reference parser agrees; raise CheckError otherwise."""
    try:
        tree = parse(src)
    except ParseError as e:
        raise CheckError(f"parse error: {e}") from e
    masked = mask_grafana(src, tree)
    has_vars = masked != src
    try:
        reference = promql_parser.parse(masked)
    except (ValueError, RuntimeError) as e:
        raise CheckError(f"reference parser rejected expression: {e}") from e
    ours = canon_ours(parse(masked)) if has_vars else canon_ours(tree)
    theirs = canon_reference(reference)
    if ours != theirs:
        raise CheckError(f"parsers disagree:\n ours:   {ours}\n theirs: {theirs}")
    return Parsed(src, tree, has_vars)
