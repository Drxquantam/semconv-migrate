"""Decode JSON strings and YAML scalars while recording where each character came from.

A `Layer` maps every character of a decoded string back to an offset in the text that
contains it, and can encode replacement text for that context. Layers compose, so a PromQL
expression inside a JSON dashboard inside a YAML ConfigMap maps back to exact file offsets.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode


class DecodeError(ValueError):
    """Text could not be decoded with exact offsets."""


@dataclass(frozen=True)
class Layer:
    """Decoded text; character i starts at `offsets[i]` in the parent, offsets[-1] is the end."""

    offsets: list[int]
    style: str
    indent: int = 0

    def encode(self, text: str) -> str:
        if self.style == "json":
            return json.dumps(text, ensure_ascii=False)[1:-1]
        if self.style == "yaml-single":
            return text.replace("'", "''")
        if self.style == "yaml-double":
            return json.dumps(text, ensure_ascii=False)[1:-1]
        if self.style == "yaml-literal":
            return text.replace("\n", "\n" + " " * self.indent)
        if "\n" in text:
            raise DecodeError("cannot insert a line break into a block or plain scalar")
        return text


def to_parent(layers: list[Layer], i: int) -> int:
    """Map an offset in the innermost decoded text to the outermost (file) text."""
    for layer in reversed(layers):
        i = layer.offsets[i]
    return i


def encode(layers: list[Layer], text: str) -> str:
    for layer in reversed(layers):
        text = layer.encode(text)
    return text


# -- JSON -----------------------------------------------------------------------------------

_JSON_ESC = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r",
             "t": "\t"}  # fmt: skip
Path = tuple[str | int, ...]


def decode_json_string(text: str, start: int) -> tuple[str, Layer, int]:
    """Decode the JSON string token starting at `text[start] == '"'`; return value, layer, end."""
    out: list[str] = []
    offsets: list[int] = []
    i = start + 1
    n = len(text)
    while True:
        if i >= n:
            raise DecodeError("unterminated JSON string")
        c = text[i]
        if c == '"':
            offsets.append(i)
            return "".join(out), Layer(offsets, "json"), i + 1
        if c == "\\":
            esc = text[i + 1]
            if esc == "u":
                code = int(text[i + 2 : i + 6], 16)
                width = 6
                if 0xD800 <= code < 0xDC00 and text[i + 6 : i + 8] == "\\u":
                    low = int(text[i + 8 : i + 12], 16)
                    code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                    width = 12
                offsets.append(i)
                out.append(chr(code))
                i += width
                continue
            if esc not in _JSON_ESC:
                raise DecodeError(f"bad JSON escape at {i}")
            offsets.append(i)
            out.append(_JSON_ESC[esc])
            i += 2
            continue
        offsets.append(i)
        out.append(c)
        i += 1


class _JsonScanner:
    """Minimal JSON parser that records the token span of every string value."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.i = 0
        self.strings: dict[Path, tuple[str, Layer, int]] = {}

    def ws(self) -> None:
        t = self.text
        while self.i < len(t) and t[self.i] in " \t\r\n":
            self.i += 1

    def value(self, path: Path) -> Any:
        self.ws()
        c = self.text[self.i : self.i + 1]
        if c == "{":
            self.i += 1
            obj: dict[str, Any] = {}
            self.ws()
            if self.text[self.i] == "}":
                self.i += 1
                return obj
            while True:
                self.ws()
                key, _, self.i = decode_json_string(self.text, self.i)
                self.ws()
                if self.text[self.i] != ":":
                    raise DecodeError(f"expected ':' at {self.i}")
                self.i += 1
                obj[key] = self.value((*path, key))
                self.ws()
                if self.text[self.i] == ",":
                    self.i += 1
                    continue
                if self.text[self.i] == "}":
                    self.i += 1
                    return obj
                raise DecodeError(f"expected ',' or '}}' at {self.i}")
        if c == "[":
            self.i += 1
            arr: list[Any] = []
            self.ws()
            if self.text[self.i] == "]":
                self.i += 1
                return arr
            while True:
                arr.append(self.value((*path, len(arr))))
                self.ws()
                if self.text[self.i] == ",":
                    self.i += 1
                    continue
                if self.text[self.i] == "]":
                    self.i += 1
                    return arr
                raise DecodeError(f"expected ',' or ']' at {self.i}")
        if c == '"':
            start = self.i
            value, layer, self.i = decode_json_string(self.text, self.i)
            self.strings[path] = (value, layer, start)
            return value
        dec = json.JSONDecoder()
        val, end = dec.raw_decode(self.text, self.i)
        self.i = end
        return val


def scan_json(text: str) -> tuple[Any, dict[Path, tuple[str, Layer, int]]]:
    """Parse JSON text; also return {path: (string, layer, token_start)} for every string value."""
    s = _JsonScanner(text)
    value = s.value(())
    s.ws()
    if s.i != len(text):
        raise DecodeError(f"trailing data at {s.i}")
    return value, s.strings


# -- YAML -----------------------------------------------------------------------------------


def _fold_lines(
    text: str, start: int, end: int, quote: str | None
) -> tuple[list[str], list[int], int]:
    """Decode a flow scalar body text[start:end] (plain, '...' or "..."), with offsets."""
    out: list[str] = []
    offs: list[int] = []
    i = start
    pending_break = False
    pending_breaks = 0
    break_off = start
    while i < end:
        c = text[i]
        if c in "\r\n":
            # Remove trailing whitespace before a line break (unless escaped, handled below).
            while out and out[-1] in " \t" and offs[-1] >= break_off:
                out.pop()
                offs.pop()
            if not pending_break:
                pending_break = True
                pending_breaks = 0
                break_off = i
            else:
                pending_breaks += 1
            i += 2 if text[i : i + 2] == "\r\n" else 1
            while i < end and text[i] in " \t":
                i += 1
            continue
        if pending_break:
            if pending_breaks:
                out.extend("\n" * pending_breaks)
                offs.extend([break_off] * pending_breaks)
            else:
                out.append(" ")
                offs.append(break_off)
            pending_break = False
        if quote == "'" and c == "'" and text[i + 1 : i + 2] == "'":
            out.append("'")
            offs.append(i)
            i += 2
            continue
        if quote == '"' and c == "\\":
            nxt = text[i + 1]
            if nxt in "\r\n":
                i += 1
                i += 2 if text[i : i + 2] == "\r\n" else 1
                while i < end and text[i] in " \t":
                    i += 1
                continue
            simple = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n",
                      "v": "\v", "f": "\f", "r": "\r", "e": "\x1b", " ": " ", '"': '"',
                      "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0", "L": "\u2028",
                      "P": "\u2029"}  # fmt: skip
            if nxt in simple:
                out.append(simple[nxt])
                offs.append(i)
                i += 2
                continue
            width = {"x": 2, "u": 4, "U": 8}.get(nxt)
            if width is None:
                raise DecodeError(f"bad YAML escape at {i}")
            out.append(chr(int(text[i + 2 : i + 2 + width], 16)))
            offs.append(i)
            i += 2 + width
            continue
        out.append(c)
        offs.append(i)
        i += 1
    return out, offs, i


def _block_scalar(text: str, start: int, end: int, folded: bool) -> tuple[str, list[int], int]:
    """Decode a literal (|) or folded (>) block scalar whose indicator is at text[start]."""
    header_end = text.index("\n", start)
    header = text[start + 1 : header_end].split("#", 1)[0].strip()
    chomp = "+" if "+" in header else "-" if "-" in header else ""
    digits = "".join(ch for ch in header if ch.isdigit())
    lines: list[tuple[int, str]] = []
    pos = header_end + 1
    while pos < end:
        nl = text.find("\n", pos, end)
        line_end = end if nl == -1 else nl
        lines.append((pos, text[pos:line_end].rstrip("\r")))
        pos = line_end + 1
    if digits:
        indent = int(digits)
    else:
        indent = next((len(ln) - len(ln.lstrip(" ")) for _, ln in lines if ln.strip()), 0)
    content: list[tuple[int, str, bool]] = []  # (raw offset of text, text, is_empty)
    for off, ln in lines:
        if ln.strip() == "" and len(ln) <= indent:
            content.append((off + len(ln), "", True))
        else:
            content.append((off + indent, ln[indent:], False))
    while content and content[-1][2] and chomp != "+":
        content.pop()
    out: list[str] = []
    offs: list[int] = []
    prev_more_indented = False
    for idx, (off, body, empty) in enumerate(content):
        if idx > 0:
            prev_off, prev_body, prev_empty = content[idx - 1]
            brk = prev_off + len(prev_body)
            more = body.startswith((" ", "\t"))
            sep: str | None
            if folded and not empty and not prev_empty and not more and not prev_more_indented:
                sep = " "
            elif folded and empty:
                sep = "\n"
            elif folded and prev_empty and not empty and not more and not prev_more_indented:
                sep = None
            else:
                sep = "\n"
            if sep is not None:
                out.append(sep)
                offs.append(brk)
            prev_more_indented = more
        else:
            prev_more_indented = body.startswith((" ", "\t"))
        for k, ch in enumerate(body):
            out.append(ch)
            offs.append(off + k)
    if content and chomp != "-":
        last_off, last_body, _ = content[-1]
        out.append("\n")
        offs.append(last_off + len(last_body))
    return "".join(out), offs, indent


def decode_yaml_scalar(text: str, node: ScalarNode) -> tuple[str, Layer]:
    """Decode a YAML scalar node with per-character offsets; verified against the parser."""
    start, end = node.start_mark.index, node.end_mark.index
    style = node.style
    indent = 0
    if style in ("|", ">"):
        value, offs, indent = _block_scalar(text, start, end, style == ">")
        layer_style = "yaml-literal" if style == "|" else "yaml-folded"
    elif style in ("'", '"'):
        chars, offs, _ = _fold_lines(text, start + 1, end - 1, style)
        value = "".join(chars)
        layer_style = "yaml-single" if style == "'" else "yaml-double"
    else:
        chars, offs, _ = _fold_lines(text, start, end, None)
        value = "".join(chars)
        layer_style = "yaml-plain"
    if value != scalar_value(node):
        raise DecodeError("scalar decoding does not match the YAML parser")
    if style in ("'", '"'):
        offs.append(end - 1)
    elif offs:
        offs.append(offs[-1] + 1 if value and value[-1] != "\n" else end)
    else:
        offs.append(start)
    return value, Layer(offs, layer_style, indent)


def scalar_value(node: ScalarNode) -> str:
    """The scalar's string value (ruamel marks folds with BEL characters at compose time)."""
    return str(node.value).replace("\x07", "")


def compose_yaml(text: str) -> list[Node]:
    """Compose all YAML documents in `text` into node graphs (with positions)."""
    yaml = YAML(typ="safe", pure=False)  # libyaml when available; offsets are verified anyway
    return [doc for doc in yaml.compose_all(text) if doc is not None]


def yaml_to_python(node: Node) -> Any:
    """Plain Python value of a composed node (strings, lists, dicts; no type tags)."""
    if isinstance(node, ScalarNode):
        return scalar_value(node)
    if isinstance(node, SequenceNode):
        return [yaml_to_python(n) for n in node.value]
    if isinstance(node, MappingNode):
        return {yaml_to_python(k): yaml_to_python(v) for k, v in node.value}
    return None
