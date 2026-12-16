"""Names a Prometheus server really has, read from a file so the tool itself stays offline."""

from __future__ import annotations

import json
from pathlib import Path


class LiveNamesError(ValueError):
    """The file does not hold a usable list of names."""


def read_names(path: Path) -> frozenset[str]:
    """Names from a saved `/api/v1/label/__name__/values` or `/api/v1/labels` response, or from
    a text file with one name per line.

    A missing name is treated as "not sent", so anything that is not clearly a full list
    (an error response, an empty list, a login page) is rejected instead of guessed at.
    """
    try:
        text = path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError) as e:
        raise LiveNamesError(f"{path}: {e}") from e
    if text.startswith(("{", "[")):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise LiveNamesError(f"{path}: not valid JSON: {e}") from e
        if isinstance(data, dict):
            if data.get("status") == "error":
                raise LiveNamesError(f"{path}: Prometheus returned an error: {data.get('error')}")
            data = data.get("data")
        if not isinstance(data, list) or not all(isinstance(n, str) for n in data):
            raise LiveNamesError(f"{path}: expected a list of names")
        names = frozenset(data)
    else:
        lines = (line.strip() for line in text.splitlines())
        names = frozenset(line for line in lines if line and not line.startswith("#"))
        bad = next((n for n in names if len(n.split()) > 1 or n.startswith("<")), None)
        if bad is not None:
            raise LiveNamesError(f"{path}: expected one name per line, found {bad[:60]!r}")
    if not names:
        raise LiveNamesError(f"{path}: no names found")
    return names
