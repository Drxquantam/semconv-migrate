"""Span-preserving PromQL tokenizer that also understands Grafana template variables."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class LexError(ValueError):
    """The input cannot be tokenized as PromQL."""


class Kind(StrEnum):
    IDENT = "ident"
    NUMBER = "number"
    DURATION = "duration"
    STRING = "string"
    GVAR = "gvar"
    LPAREN = "("
    RPAREN = ")"
    LBRACE = "{"
    RBRACE = "}"
    LBRACK = "["
    RBRACK = "]"
    COMMA = ","
    COLON = ":"
    OP = "op"
    EOF = "eof"


@dataclass(frozen=True)
class Token:
    kind: Kind
    text: str
    start: int
    end: int


_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>\#[^\n]*)
  | (?P<gvar>\$\{[^}\s]+\}|\$__\w+|\$\w+|\[\[\w+(?::\w+)?\]\])
  | (?P<string>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`[^`]*`)
  | (?P<duration>(?:\d+(?:ms|[smhdwy]))+(?![\w.]))
  | (?P<number>0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<ident>(?:[A-Za-z_]|:(?=[A-Za-z_:]))[A-Za-z0-9_:]*)
  | (?P<op>==|!=|>=|<=|=~|!~|[=<>+\-*/%^@])
  | (?P<punct>[(){}\[\],:])
    """,
    re.VERBOSE,
)

_PUNCT = {
    "(": Kind.LPAREN,
    ")": Kind.RPAREN,
    "{": Kind.LBRACE,
    "}": Kind.RBRACE,
    "[": Kind.LBRACK,
    "]": Kind.RBRACK,
    ",": Kind.COMMA,
    ":": Kind.COLON,
}


def lex(src: str) -> list[Token]:
    """Tokenize `src`, dropping whitespace and comments; always ends with an EOF token."""
    pos, out = 0, []
    while pos < len(src):
        m = _TOKEN_RE.match(src, pos)
        if m is None:
            raise LexError(f"unexpected character {src[pos]!r} at offset {pos}")
        group = m.lastgroup
        assert group is not None
        text = m.group()
        if group == "punct":
            out.append(Token(_PUNCT[text], text, m.start(), m.end()))
        elif group not in ("ws", "comment"):
            out.append(Token(Kind(group), text, m.start(), m.end()))
        pos = m.end()
    out.append(Token(Kind.EOF, "", len(src), len(src)))
    return out


_GO_ESCAPES = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
               "\\": "\\", "'": "'", '"': '"'}  # fmt: skip


def decode_string(text: str) -> str:
    """Decode a PromQL string literal (Go-style escapes; backticks are raw)."""
    quote, body = text[0], text[1:-1]
    if quote == "`":
        return body
    out: list[str] = []
    i = 0
    while i < len(body):
        c = body[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        nxt = body[i + 1]
        if nxt in _GO_ESCAPES:
            out.append(_GO_ESCAPES[nxt])
            i += 2
        elif nxt == "x":
            out.append(chr(int(body[i + 2 : i + 4], 16)))
            i += 4
        elif nxt == "u":
            out.append(chr(int(body[i + 2 : i + 6], 16)))
            i += 6
        elif nxt == "U":
            out.append(chr(int(body[i + 2 : i + 10], 16)))
            i += 10
        elif nxt in "01234567":
            out.append(chr(int(body[i + 1 : i + 4], 8)))
            i += 4
        else:
            raise LexError(f"unknown escape \\{nxt} in {text!r}")
    return "".join(out)


def encode_string(value: str, quote: str = '"') -> str:
    """Encode `value` as a PromQL string literal using the given quote style."""
    if quote == "`" and "`" not in value:
        return f"`{value}`"
    if quote not in "\"'":
        quote = '"'
    escaped = value.replace("\\", "\\\\").replace(quote, "\\" + quote).replace("\n", "\\n")
    return f"{quote}{escaped}{quote}"
