"""Find candidate dashboard and rule files, honouring .gitignore and .semconv-migrate-ignore."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pathspec

EXTENSIONS = (".json", ".yaml", ".yml")
ALWAYS_SKIP = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "dist",
    "build",
    ".terraform",
}
IGNORE_FILE = ".semconv-migrate-ignore"
MAX_BYTES = 20 * 1024 * 1024


def _spec(root: Path) -> pathspec.PathSpec:  # type: ignore[type-arg]
    lines: list[str] = []
    for name in (".gitignore", IGNORE_FILE):
        p = root / name
        if p.is_file():
            lines.extend(p.read_text(encoding="utf-8", errors="replace").splitlines())
    return pathspec.PathSpec.from_lines("gitignore", lines)


def discover(paths: list[Path]) -> Iterator[tuple[Path, str]]:
    """Yield (absolute path, display path) for every candidate file under `paths`."""
    for base in paths:
        base = base.resolve()
        if base.is_file():
            yield base, base.name
            continue
        spec = _spec(base)
        for dirpath, dirnames, filenames in os.walk(base):
            rel_dir = Path(dirpath).relative_to(base)
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d not in ALWAYS_SKIP and not spec.match_file(f"{(rel_dir / d).as_posix()}/")
            )
            for name in sorted(filenames):
                if not name.lower().endswith(EXTENSIONS):
                    continue
                rel = (rel_dir / name).as_posix()
                if spec.match_file(rel):
                    continue
                full = Path(dirpath) / name
                try:
                    if full.stat().st_size > MAX_BYTES:
                        continue
                except OSError:
                    continue
                yield full, rel
