"""Recursive-descent PromQL parser producing a span-annotated tree (see promql/ast.py)."""

from __future__ import annotations

import math
import re

from semconv_migrate.promql.ast import (
    Aggregate,
    At,
    Binary,
    Call,
    Duration,
    GrafanaVar,
    Matcher,
    MatrixSelector,
    Name,
    Node,
    NumberLit,
    Paren,
    Selector,
    StringLit,
    Subquery,
    Unary,
    VectorMatching,
)
from semconv_migrate.promql.lexer import Kind, LexError, Token, decode_string, lex


class ParseError(ValueError):
    """The input is not PromQL this parser understands."""


AGGREGATORS = {
    "sum", "avg", "count", "min", "max", "group", "stddev", "stdvar", "topk", "bottomk",
    "count_values", "quantile", "limitk", "limit_ratio",
}  # fmt: skip
PARAM_AGGREGATORS = {"topk", "bottomk", "count_values", "quantile", "limitk", "limit_ratio"}

# Binary precedence, lowest first.
PRECEDENCE = {
    "or": 1,
    "and": 2, "unless": 2,
    "==": 3, "!=": 3, "<=": 3, "<": 3, ">=": 3, ">": 3,
    "+": 4, "-": 4,
    "*": 5, "/": 5, "%": 5, "atan2": 5,
    "^": 6,
}  # fmt: skip
COMPARISON_OPS = {"==", "!=", "<=", "<", ">=", ">"}
SET_OPS = {"and", "or", "unless"}
MATCH_OPS = {"=", "!=", "=~", "!~"}

_DURATION_RE = re.compile(r"(\d+)(ms|[smhdwy])")
_UNIT_SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}


def duration_seconds(text: str) -> float:
    """Seconds in a PromQL duration such as '1h30m'."""
    return float(sum(int(n) * _UNIT_SECONDS[u] for n, u in _DURATION_RE.findall(text)))


def parse_number(text: str) -> float:
    low = text.lower()
    if low == "inf":
        return math.inf
    if low == "nan":
        return math.nan
    if low.startswith("0x"):
        return float(int(text, 16))
    return float(text)


class _Parser:
    def __init__(self, src: str) -> None:
        self.src = src
        try:
            self.toks = lex(src)
        except LexError as e:
            raise ParseError(str(e)) from e
        self.i = 0

    # -- token helpers -------------------------------------------------------------------
    def peek(self, ahead: int = 0) -> Token:
        return self.toks[min(self.i + ahead, len(self.toks) - 1)]

    def next(self) -> Token:
        tok = self.toks[self.i]
        self.i += 1
        return tok

    def expect(self, kind: Kind, text: str | None = None) -> Token:
        tok = self.next()
        if tok.kind != kind or (text is not None and tok.text != text):
            want = text or kind.value
            raise ParseError(f"expected {want!r} at offset {tok.start}, got {tok.text!r}")
        return tok

    def is_ident(self, *words: str, ahead: int = 0) -> bool:
        tok = self.peek(ahead)
        return tok.kind == Kind.IDENT and tok.text.lower() in words

    # -- expressions ---------------------------------------------------------------------
    def parse(self) -> Node:
        if self.peek().kind == Kind.EOF:
            raise ParseError("empty expression")
        node = self.expr(0)
        if self.peek().kind != Kind.EOF:
            tok = self.peek()
            raise ParseError(f"unexpected {tok.text!r} at offset {tok.start}")
        return node

    def binary_op(self) -> str | None:
        tok = self.peek()
        if tok.kind == Kind.OP and tok.text in PRECEDENCE:
            return tok.text
        if tok.kind == Kind.IDENT and tok.text.lower() in ("and", "or", "unless", "atan2"):
            return tok.text.lower()
        return None

    def expr(self, min_prec: int) -> Node:
        left = self.unary()
        while True:
            op = self.binary_op()
            if op is None:
                return left
            prec = PRECEDENCE[op]
            if prec < min_prec:
                return left
            op_tok = self.next()
            return_bool = False
            if self.is_ident("bool"):
                self.next()
                return_bool = True
            matching = self.vector_matching()
            right = self.expr(prec if op == "^" else prec + 1)
            left = Binary(
                left.start, right.end, op, left, right, return_bool, matching, op_tok.start
            )

    def vector_matching(self) -> VectorMatching | None:
        kind: str | None = None
        labels: list[Name] = []
        if self.is_ident("on", "ignoring"):
            kind = self.next().text.lower()
            labels = self.label_list()
        group: str | None = None
        include: list[Name] = []
        if self.is_ident("group_left", "group_right"):
            group = self.next().text.lower().removeprefix("group_")
            if self.peek().kind == Kind.LPAREN:
                include = self.label_list()
        if kind is None and group is None:
            return None
        return VectorMatching(kind, labels, group, include)

    def unary(self) -> Node:
        tok = self.peek()
        if tok.kind == Kind.OP and tok.text in ("+", "-"):
            self.next()
            operand = self.expr(PRECEDENCE["^"])
            if tok.text == "+":
                return operand
            return Unary(tok.start, operand.end, "-", operand)
        return self.postfix(self.primary())

    def postfix(self, node: Node) -> Node:
        while True:
            tok = self.peek()
            if tok.kind == Kind.LBRACK:
                node = self.range_or_subquery(node)
            elif self.is_ident("offset"):
                self.next()
                dur = self.duration(allow_negative=True)
                node = self._set_mod(node, offset=dur)
            elif tok.kind == Kind.OP and tok.text == "@":
                self.next()
                node = self._set_mod(node, at=self.at_modifier(tok))
            else:
                return node

    def _set_mod(self, node: Node, offset: Duration | None = None, at: At | None = None) -> Node:
        if not isinstance(node, Selector | MatrixSelector | Subquery):
            raise ParseError(f"offset/@ not allowed here (offset {node.start})")
        if offset is not None:
            if node.offset is not None:
                raise ParseError("offset may not be set multiple times")
            node.offset = offset
            node.end = offset.end
        if at is not None:
            if node.at is not None:
                raise ParseError("@ may not be set multiple times")
            node.at = at
            node.end = at.end
        return node

    def at_modifier(self, at_tok: Token) -> At:
        tok = self.peek()
        if self.is_ident("start", "end"):
            self.next()
            self.expect(Kind.LPAREN)
            close = self.expect(Kind.RPAREN)
            return At(at_tok.start, close.end, tok.text.lower())
        sign = 1.0
        if tok.kind == Kind.OP and tok.text in "+-":
            self.next()
            sign = -1.0 if tok.text == "-" else 1.0
        num = self.expect(Kind.NUMBER)
        return At(at_tok.start, num.end, "at", sign * parse_number(num.text))

    def duration(self, allow_negative: bool = False) -> Duration:
        tok = self.next()
        negative = False
        start = tok.start
        if allow_negative and tok.kind == Kind.OP and tok.text == "-":
            negative = True
            tok = self.next()
        if tok.kind == Kind.DURATION:
            secs = duration_seconds(tok.text)
            return Duration(start, tok.end, tok.text, -secs if negative else secs, negative)
        if tok.kind == Kind.NUMBER:
            secs = parse_number(tok.text)
            return Duration(start, tok.end, tok.text, -secs if negative else secs, negative)
        if tok.kind == Kind.GVAR:
            return Duration(start, tok.end, tok.text, None, negative)
        raise ParseError(f"expected duration at offset {tok.start}, got {tok.text!r}")

    def range_or_subquery(self, node: Node) -> Node:
        self.expect(Kind.LBRACK)
        rng = self.duration()
        if self.peek().kind == Kind.COLON:
            self.next()
            step = None if self.peek().kind == Kind.RBRACK else self.duration()
            close = self.expect(Kind.RBRACK)
            return Subquery(node.start, close.end, node, rng, step)
        close = self.expect(Kind.RBRACK)
        if not isinstance(node, Selector) or node.offset is not None or node.at is not None:
            raise ParseError(f"range selector needs a plain vector selector (offset {node.start})")
        return MatrixSelector(node.start, close.end, node, rng)

    def primary(self) -> Node:
        tok = self.peek()
        if tok.kind == Kind.NUMBER:
            self.next()
            return NumberLit(tok.start, tok.end, parse_number(tok.text), tok.text)
        if tok.kind == Kind.STRING:
            self.next()
            return StringLit(tok.start, tok.end, decode_string(tok.text), tok.text)
        if tok.kind == Kind.LPAREN:
            self.next()
            inner = self.expr(0)
            close = self.expect(Kind.RPAREN)
            return Paren(tok.start, close.end, inner)
        if tok.kind == Kind.LBRACE:
            return self.selector(None, tok.start)
        if tok.kind == Kind.GVAR:
            name = self.name_parts()
            if self.peek().kind == Kind.LPAREN:
                return self.call_rest(name.start, name.value)
            if self.peek().kind == Kind.LBRACE:
                return self.selector(name, name.start)
            if name.value == tok.text:
                return GrafanaVar(tok.start, tok.end, tok.text)
            return Selector(name.start, name.end, name)
        if tok.kind == Kind.IDENT:
            word = tok.text
            nxt = self.peek(1)
            if word.lower() in AGGREGATORS and (
                nxt.kind == Kind.LPAREN or self.is_ident("by", "without", ahead=1)
            ):
                return self.aggregate()
            if nxt.kind == Kind.LPAREN:
                return self.call()
            if word.lower() in ("inf", "nan") and nxt.kind != Kind.LBRACE:
                self.next()
                return NumberLit(tok.start, tok.end, parse_number(word), word)
            name = self.name_parts()
            if self.peek().kind == Kind.LBRACE:
                return self.selector(name, name.start)
            return Selector(name.start, name.end, name)
        raise ParseError(f"unexpected {tok.text or 'end of input'!r} at offset {tok.start}")

    def name_parts(self) -> Name:
        """An identifier, possibly glued to Grafana variables (e.g. `${prefix}_requests_total`)."""
        first = self.next()
        parts = [first]
        while self.peek().kind in (Kind.IDENT, Kind.GVAR) and self.peek().start == parts[-1].end:
            parts.append(self.next())
        dynamic = any(p.kind == Kind.GVAR for p in parts)
        text = self.src[first.start : parts[-1].end]
        return Name(first.start, parts[-1].end, text, quoted=False, dynamic=dynamic)

    def label_name(self) -> Name:
        tok = self.peek()
        if tok.kind == Kind.STRING:
            self.next()
            return Name(tok.start, tok.end, decode_string(tok.text), quoted=True)
        if tok.kind in (Kind.IDENT, Kind.GVAR):
            return self.name_parts()
        raise ParseError(f"expected label name at offset {tok.start}, got {tok.text!r}")

    def label_list(self) -> list[Name]:
        self.expect(Kind.LPAREN)
        labels: list[Name] = []
        while self.peek().kind != Kind.RPAREN:
            labels.append(self.label_name())
            if self.peek().kind == Kind.COMMA:
                self.next()
            elif self.peek().kind == Kind.GVAR:
                continue  # `by (job $extra)`: the variable usually expands to ", label"
            elif self.peek().kind != Kind.RPAREN:
                raise ParseError(f"expected ',' or ')' at offset {self.peek().start}")
        self.expect(Kind.RPAREN)
        return labels

    def selector(self, name: Name | None, start: int) -> Selector:
        self.expect(Kind.LBRACE)
        groups: list[list[Matcher]] = [[]]
        while self.peek().kind != Kind.RBRACE:
            tok = self.peek()
            nxt = self.peek(1)
            if tok.kind == Kind.STRING and not (nxt.kind == Kind.OP and nxt.text in MATCH_OPS):
                self.next()
                if name is not None:
                    raise ParseError("metric name must not be set twice")
                name = Name(tok.start, tok.end, decode_string(tok.text), quoted=True)
            else:
                label = self.label_name()
                op_tok = self.next()
                if op_tok.kind != Kind.OP or op_tok.text not in MATCH_OPS:
                    raise ParseError(f"expected matcher operator at offset {op_tok.start}")
                val_tok = self.expect(Kind.STRING)
                value = StringLit(val_tok.start, val_tok.end, decode_string(val_tok.text),
                                  val_tok.text)  # fmt: skip
                groups[-1].append(Matcher(label.start, val_tok.end, label, op_tok.text, value))
            if self.peek().kind == Kind.COMMA:
                self.next()
            elif self.is_ident("or"):
                self.next()
                groups.append([])
            elif self.peek().kind != Kind.RBRACE:
                raise ParseError(f"expected ',' or '}}' at offset {self.peek().start}")
        close = self.expect(Kind.RBRACE)
        sel = Selector(start, close.end, name, groups[0], groups[1:])
        for m in sel.all_matchers():
            if m.label.value == "__name__" and name is not None and not name.dynamic:
                raise ParseError("metric name must not be set twice")
        if name is None and not any(m.op in ("=", "=~") or m.value.value for m in sel.matchers):
            raise ParseError("vector selector must contain at least one non-empty matcher")
        return sel

    def call(self) -> Call:
        func = self.next()
        return self.call_rest(func.start, func.text)

    def call_rest(self, start: int, func: str) -> Call:
        """Arguments of a call to `func` (a function name or a Grafana variable)."""
        self.expect(Kind.LPAREN)
        args: list[Node] = []
        while self.peek().kind != Kind.RPAREN:
            args.append(self.expr(0))
            if self.peek().kind == Kind.COMMA:
                self.next()
            elif self.peek().kind != Kind.RPAREN:
                raise ParseError(f"expected ',' or ')' at offset {self.peek().start}")
        close = self.expect(Kind.RPAREN)
        return Call(start, close.end, func, args)

    def aggregate(self) -> Aggregate:
        op = self.next()
        grouping: list[Name] | None = None
        without = False
        if self.is_ident("by", "without"):
            without = self.next().text.lower() == "without"
            grouping = self.label_list()
        self.expect(Kind.LPAREN)
        args: list[Node] = []
        while self.peek().kind != Kind.RPAREN:
            args.append(self.expr(0))
            if self.peek().kind == Kind.COMMA:
                self.next()
            elif self.peek().kind != Kind.RPAREN:
                raise ParseError(f"expected ',' or ')' at offset {self.peek().start}")
        close = self.expect(Kind.RPAREN)
        end = close.end
        if grouping is None and self.is_ident("by", "without"):
            without = self.next().text.lower() == "without"
            grouping = self.label_list()
            end = self.toks[self.i - 1].end
        name = op.text.lower()
        want = 2 if name in PARAM_AGGREGATORS else 1
        if len(args) != want:
            raise ParseError(f"{name} expects {want} argument(s), got {len(args)}")
        param = args[0] if want == 2 else None
        return Aggregate(op.start, end, name, args[-1], param, grouping, without)


def parse(src: str) -> Node:
    """Parse PromQL (optionally containing Grafana variables) into a span-annotated tree."""
    return _Parser(src).parse()
