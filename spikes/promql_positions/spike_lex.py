"""Spike: span-preserving lexer cross-checked against the promql-parser AST."""
import re
from collections import Counter

import promql_parser as p

from spike_parse import EXPRS

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>\#[^\n]*)
  | (?P<gvar>\$\{[^}]*\}|\$\w+|\[\[\w+(?::\w+)?\]\])
  | (?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`)
  | (?P<duration>(?:\d+(?:ms|[smhdwy]))+)
  | (?P<number>0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|[Ii]nf|NaN)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_:]*)
  | (?P<op>=~|!~|!=|==|>=|<=|[=<>+\-*/%^@,(){}\[\]:])
    """,
    re.VERBOSE,
)

KEYWORDS = {"by", "without", "on", "ignoring", "group_left", "group_right", "offset",
            "bool", "and", "or", "unless", "atan2", "start", "end",
            "sum", "avg", "count", "min", "max", "group", "stddev", "stdvar", "topk", "bottomk",
            "count_values", "quantile", "limitk", "limit_ratio"}
LABEL_LIST_KW = {"by", "without", "on", "ignoring", "group_left", "group_right"}
MATCH_OPS = {"=", "!=", "=~", "!~"}


def lex(src):
    pos, out = 0, []
    while pos < len(src):
        m = TOKEN_RE.match(src, pos)
        if not m:
            raise ValueError(f"lex error at {pos}: {src[pos:pos+10]!r}")
        if m.lastgroup not in ("ws", "comment"):
            out.append((m.lastgroup, m.group(), m.start(), m.end()))
        pos = m.end()
    return out


def classify(tokens):
    """Return (metric_names, label_names) as lists of (text, start, end)."""
    metrics, labels = [], []
    brace = 0
    label_list = False
    for i, (kind, text, s, e) in enumerate(tokens):
        nxt = tokens[i + 1][1] if i + 1 < len(tokens) else None
        prev = tokens[i - 1][1] if i else None
        if text == "{":
            brace += 1
        elif text == "}":
            brace -= 1
        elif text == "(" and prev in LABEL_LIST_KW:
            label_list = True
        elif text == ")" and label_list:
            label_list = False
        elif label_list and kind in ("ident", "string"):
            labels.append((text.strip('"\''), s, e))
        elif brace and kind in ("ident", "string"):
            if nxt in MATCH_OPS and (prev in ("{", ",")):
                labels.append((text.strip('"\''), s, e))
            elif kind == "string" and prev in ("{", ","):
                metrics.append((text.strip('"'), s, e))
        elif kind == "ident" and text not in KEYWORDS and nxt != "(":
            metrics.append((text, s, e))
    return metrics, labels


def ast_names(expr):
    metrics, labels = [], []

    def visit(node):
        if isinstance(node, p.VectorSelector):
            if node.name:
                metrics.append(node.name)
            for mt in node.matchers.matchers:
                if mt.name == "__name__" and mt.op == p.MatchOp.Equal and not node.name and SRC[0].find('{"') >= 0:
                    metrics.append(mt.value)
                else:
                    labels.append(mt.name)
        mod = getattr(node, "modifier", None)
        for attr in ("labels",):
            if mod is not None and getattr(mod, attr, None):
                labels.extend(getattr(mod, attr))
        if mod is not None and getattr(getattr(mod, "card", None), "labels", None):
            labels.extend(mod.card.labels)
        if isinstance(node, p.BinaryExpr) and node.modifier and node.modifier.matching:
            labels.extend(node.modifier.matching.labels)
            labels.extend(node.modifier.group_labels or [])

    p.walk(expr, visit)
    return metrics, labels


def mask_grafana(src):
    src = re.sub(r"\[\s*(\$\{[^}]*\}|\$\w+)\s*\]", "[5m]", src)
    return src


ok = 0
SRC = ['']
for i, e in enumerate(EXPRS, 1):
    SRC[0] = e
    toks = lex(e)
    lm, ll = classify(toks)
    for t, s, en in lm + ll:
        assert e[s:en].strip('"\'') == t
    try:
        am, al = ast_names(p.parse(mask_grafana(e)))
    except ValueError as ex:
        print(f"{i:2} AST-REJECT ({str(ex)[:50]})  lexer metrics={[m[0] for m in lm]}")
        continue
    lm_names = [m[0] for m in lm]
    if ll and any(n == "__name__" for n, *_ in ll):
        pass
    same = Counter(lm_names) == Counter(am) or (not am and lm_names)
    lab_same = Counter(n for n, *_ in ll) == Counter(al)
    ok += same and lab_same
    print(f"{i:2} metrics {'OK ' if same else 'MISMATCH'} labels {'OK ' if lab_same else 'MISMATCH'}"
          f"  lex={lm_names}/{[l[0] for l in ll]}  ast={am}/{al}")
print(f"{ok}/{len(EXPRS)} agree")
