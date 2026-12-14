import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from ruamel.yaml.nodes import MappingNode, ScalarNode

from semconv_migrate.extract.textmap import (
    compose_yaml,
    decode_json_string,
    decode_yaml_scalar,
    encode,
    scan_json,
)


def check_offsets(text: str, value: str, offsets: list[int]) -> None:
    assert len(offsets) == len(value) + 1
    assert offsets == sorted(offsets)
    for i, ch in enumerate(value):
        if ch.isalnum() and text[offsets[i]] != "\\":
            assert text[offsets[i]] == ch, (i, ch, text[offsets[i]])


@settings(max_examples=200, deadline=None)
@given(st.text(alphabet=st.characters(blacklist_categories=["Cs"]), max_size=40))
def test_json_string_round_trip(value: str) -> None:
    for ensure_ascii in (True, False):
        raw = json.dumps(value, ensure_ascii=ensure_ascii)
        text = f"  {raw}  "
        decoded, layer, end = decode_json_string(text, 2)
        assert decoded == value
        assert end == 2 + len(raw)
        check_offsets(text, decoded, layer.offsets)


def test_scan_json_records_string_paths() -> None:
    text = '{"a": [1, {"expr": "rate(x[5m]) > \\"1\\""}], "b": true}'
    value, strings = scan_json(text)
    assert value == json.loads(text)
    s, layer, start = strings[("a", 1, "expr")]
    assert s == 'rate(x[5m]) > "1"'
    assert text[start] == '"'
    i = s.index("x")
    assert text[layer.offsets[i]] == "x"


YAML_CASES = [
    "expr: rate(foo[5m]) > 1\n",
    "expr: 'it''s rate(foo[5m])'\n",
    'expr: "rate(foo{a=\\"b\\"}[5m])\\t> 1"\n',
    "expr: |\n  sum(rate(foo[5m]))\n    by (job)\n",
    "expr: |-\n  sum(rate(foo[5m]))\n  > 0\n",
    "expr: |+\n  foo\n\n",
    "expr: >\n  sum(rate(foo[5m]))\n  by (job)\n\n  > 1\n",
    "expr: >-\n  sum(rate(foo[5m]))\n  by (job)\n",
    "expr: sum(rate(foo[5m]))\n  by (job)\n",
    "expr: 'sum(rate(foo[5m]))\n  by (job)'\n",
    'expr: "sum(rate(foo[5m]))\n  by (job)"\n',
    'expr: "sum(rate(\\\n  foo[5m]))"\n',
    "expr: |2\n    indented\n  less\n",
    "a:\n  - expr: |\n      foo\n      bar\n    alert: X\n",
    "expr: foo # comment\n",
    "expr: >\n  a\n    more\n  b\n",
    "expr: |\r\n  sum(foo)\r\n  > 1\r\n",
]


def _scalars(node: object) -> list[ScalarNode]:
    if isinstance(node, ScalarNode):
        return [node]
    out: list[ScalarNode] = []
    if isinstance(node, MappingNode):
        for k, v in node.value:
            if isinstance(k, ScalarNode) and k.value == "expr":
                out.append(v)
            else:
                out.extend(_scalars(v))
    elif hasattr(node, "value") and isinstance(node.value, list):
        for v in node.value:
            out.extend(_scalars(v))
    return out


@pytest.mark.parametrize("text", YAML_CASES)
def test_yaml_scalar_decoding_matches_parser(text: str) -> None:
    (doc,) = compose_yaml(text)
    for node in _scalars(doc):
        if not isinstance(node, ScalarNode) or str(node.tag).endswith(":map"):
            continue
        value, layer = decode_yaml_scalar(text, node)
        assert value == node.value.replace("\x07", "")
        check_offsets(text, value, layer.offsets)


def test_encode_composes_inner_first() -> None:
    _, json_layer, _ = decode_json_string('"x"', 0)
    (doc,) = compose_yaml("v: 'x'\n")
    _, yaml_layer = decode_yaml_scalar("v: 'x'\n", doc.value[0][1])
    assert encode([yaml_layer, json_layer], 'it\'s "q"') == "it''s \\\"q\\\""


def test_literal_block_accepts_new_lines() -> None:
    text = "expr: |\n    a\n    b\n"
    (doc,) = compose_yaml(text)
    _, layer = decode_yaml_scalar(text, doc.value[0][1])
    assert encode([layer], "x\ny") == "x\n    y"


def test_yaml_offsets_with_non_ascii_and_crlf() -> None:
    text = "title: 'héllo 😀'\r\nexpr: |\r\n  sum(x)  # ünï\r\n  > 1\r\nz: plain ✓\r\n"
    (doc,) = compose_yaml(text)
    for _, node in doc.value:
        value, layer = decode_yaml_scalar(text, node)
        check_offsets(text, value, layer.offsets)
