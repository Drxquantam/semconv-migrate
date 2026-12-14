"""PromQL syntax tree where every node records its exact source span."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field


@dataclass
class Node:
    start: int
    end: int

    def children(self) -> Iterator[Node]:
        return iter(())


@dataclass
class Name(Node):
    """A metric or label name as written: bare identifier, quoted string, or Grafana variable."""

    value: str
    quoted: bool = False
    dynamic: bool = False


@dataclass
class NumberLit(Node):
    value: float
    text: str
    gvar: bool = False


@dataclass
class StringLit(Node):
    value: str
    text: str


@dataclass
class Duration(Node):
    text: str
    seconds: float | None
    negative: bool = False


@dataclass
class Matcher(Node):
    label: Name
    op: str
    value: StringLit


@dataclass
class At(Node):
    kind: str  # "at", "start" or "end"
    value: float | None = None


@dataclass
class Selector(Node):
    name: Name | None
    matchers: list[Matcher] = field(default_factory=list)
    or_groups: list[list[Matcher]] = field(default_factory=list)
    offset: Duration | None = None
    at: At | None = None

    def all_matchers(self) -> Iterator[Matcher]:
        yield from self.matchers
        for group in self.or_groups:
            yield from group


@dataclass
class MatrixSelector(Node):
    selector: Selector
    range: Duration
    offset: Duration | None = None
    at: At | None = None

    def children(self) -> Iterator[Node]:
        yield self.selector


@dataclass
class Subquery(Node):
    expr: Node
    range: Duration
    step: Duration | None
    offset: Duration | None = None
    at: At | None = None

    def children(self) -> Iterator[Node]:
        yield self.expr


@dataclass
class Paren(Node):
    expr: Node

    def children(self) -> Iterator[Node]:
        yield self.expr


@dataclass
class Unary(Node):
    op: str
    expr: Node

    def children(self) -> Iterator[Node]:
        yield self.expr


@dataclass
class VectorMatching:
    kind: str | None  # "on", "ignoring" or None
    labels: list[Name]
    group: str | None  # "left", "right" or None
    include: list[Name]


@dataclass
class Binary(Node):
    op: str
    lhs: Node
    rhs: Node
    return_bool: bool = False
    matching: VectorMatching | None = None
    op_start: int = 0

    def children(self) -> Iterator[Node]:
        yield self.lhs
        yield self.rhs


@dataclass
class Aggregate(Node):
    op: str
    expr: Node
    param: Node | None
    grouping: list[Name] | None  # None when no by/without clause
    without: bool = False

    def children(self) -> Iterator[Node]:
        if self.param is not None:
            yield self.param
        yield self.expr


@dataclass
class Call(Node):
    func: str
    args: list[Node]

    def children(self) -> Iterator[Node]:
        yield from self.args


@dataclass
class GrafanaVar(Node):
    """A Grafana variable standing in for a whole expression or number."""

    text: str


def walk(node: Node) -> Iterator[Node]:
    """Yield `node` and all its descendants, depth-first in source order."""
    yield node
    for child in node.children():
        yield from walk(child)
