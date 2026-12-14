# 0001: Exact PromQL spans via a Python lexer cross-checked against promql-parser

Status: accepted (2026-12-14)

## Context

Rewrites must be surgical: change only the metric name, label key or number literal, and keep
the user's formatting, comments and Grafana variables. That needs a source span for every
name we may rewrite.

## Findings (spike in `spikes/promql_positions/`)

`promql-parser` 0.12.0 (Python, Rust-backed):

- Exposes a full AST plus `walk` and `transform`, but **no node carries a source position**.
- `str(ast)` does not round-trip: it adds `{}`, moves `by (...)` after the aggregation,
  prints `1e3` as `1000`, drops comments and newlines, and prints UTF-8 label names
  **unquoted** (`http.request.method="GET"`), which is invalid PromQL. Printing the AST
  can never be our rewrite mechanism.
- Rejects Grafana variables in range position (`[$__rate_interval]`, `[$__interval]`).
  Real dashboards are full of these, so they must be masked before parsing.
- Accepts Prometheus 3 UTF-8 selectors (`{"http.server.request.duration"}`) and represents
  the quoted name as a `__name__` matcher.

Prometheus's Go parser (`promql/parser/ast.go`, `model/labels/matcher.go`, `main`):

- `PosRange` exists on `VectorSelector`, `NumberLiteral`, `StringLiteral`, `Call`,
  `AggregateExpr`, `ParenExpr`, but **not** on individual `labels.Matcher`s, on
  `AggregateExpr.Grouping` labels, or on `VectorMatching` (`on`/`ignoring`/`group_left`)
  labels. A Go helper would still need its own lexer for label spans, plus a static
  binary per platform in every wheel.

Prototype (`spike_lex.py`): a regex-driven tokenizer (not regex rewriting) plus context
classification of tokens. On 20 tricky expressions, the multiset of metric and label names
found by the lexer matched the AST on 19. The 20th (`foo{__name__=~"..."}`) is invalid
PromQL that Prometheus also rejects. Every span sliced back to its token exactly.

## Decision

Pure Python:

1. A span-preserving lexer (`promql/lexer.py`) that understands Grafana variables
   (`$var`, `${var:fmt}`, `[[var]]`, `$__rate_interval`) as their own tokens.
2. Mask Grafana variables, then parse with `promql-parser` to validate and to build the AST.
3. Cross-check: the lexer's names must equal the AST's names for the expression;
   any mismatch makes the expression `manual` rather than risking an edit.
4. After a rewrite, re-parse and assert the new AST equals the old AST with the intended
   renames applied (via `promql_parser.transform`).

## Consequences and engine requirements surfaced

- Label names also appear as **string arguments**: `label_replace(..., "dst", ..., "src", ...)`,
  `label_join`, `count_values("label", ...)`, `sort_by_label`. The engine needs explicit
  per-function rules for these; neither the AST nor the lexer flags them generically.
- `__name__` matchers carry metric names as values, sometimes regexes (`=~"http_server_.*"`).
  Regex values are `needs_review` at best.
- Pin `promql-parser` to a minor range; its AST attribute names are our contract.
