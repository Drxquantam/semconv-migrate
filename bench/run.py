"""Benchmark semconv-migrate on a corpus of real repositories.

For each corpus directory: scan, apply safe+review fixes to a copy, verify every rewrite, re-scan
to check the fixes are complete and idempotent, and time it. Writes a Markdown table.

    python bench/run.py --corpus bench/corpus.toml --root <clones> --out bench/RESULTS.md
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from semconv_migrate.engine.analyze import Options
from semconv_migrate.kb.index import load_default
from semconv_migrate.rewrite import RewriteError, plan_file, write
from semconv_migrate.scan import scan


@dataclass
class Row:
    name: str
    commit: str
    files: int
    queries: int
    unparsed: int
    safe: int
    review: int
    manual: int
    fixed_files: int
    rewrite_failures: int
    left_after_fix: int
    seconds: float


def run_one(name: str, path: Path) -> Row:
    index = load_default()
    commit = subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
                            capture_output=True, text=True, check=False).stdout.strip()  # fmt: skip
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "c"
        shutil.copytree(path, work, ignore=shutil.ignore_patterns(".git"))
        t0 = time.perf_counter()
        result, scans = scan([work], index, Options())
        failures = fixed = 0
        for fs in scans:
            try:
                plan = plan_file(fs, include_review=True, transition=False)
            except RewriteError as e:
                failures += 1
                print(f"  rewrite failed: {e}")
                continue
            if plan is not None:
                write(fs, plan)
                fixed += 1
        seconds = time.perf_counter() - t0
        after, _ = scan([work], index, Options())
        c = result.counts()
        left = sum(1 for f in after.findings if f.confidence.value != "manual")
        for e in result.errors:
            print(f"  error: {e.file}: {e.error}")
        return Row(name, commit, result.files_with_queries, result.queries,
                   result.queries_unparsed, c["safe"], c["needs_review"], c["manual"], fixed,
                   failures, left, seconds)  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", type=Path, default=Path(__file__).with_name("corpus.toml"))
    ap.add_argument("--root", type=Path, required=True, help="Directory holding the clones.")
    ap.add_argument("--out", type=Path, default=Path(__file__).with_name("RESULTS.md"))
    args = ap.parse_args()
    corpus = tomllib.loads(args.corpus.read_text(encoding="utf-8"))
    rows: list[Row] = []
    for entry in corpus["repo"]:
        path = args.root / entry["dir"] / entry.get("subdir", "")
        print(f"{entry['name']}: {path}")
        rows.append(run_one(entry["name"], path))
    header = ("| Corpus | Commit | Files with queries | Queries | Not parsed | Safe | Review | "
              "Manual | Files fixed | Rewrite failures | Left after fix | Time (s) |")  # fmt: skip
    lines = [header, "|" + "---|" * 12]
    for r in rows:
        lines.append(f"| {r.name} | `{r.commit}` | {r.files} | {r.queries} | {r.unparsed} | "
                     f"{r.safe} | {r.review} | {r.manual} | {r.fixed_files} | "
                     f"{r.rewrite_failures} | {r.left_after_fix} | {r.seconds:.2f} |")  # fmt: skip
    table = "\n".join(lines) + "\n"
    print(table)
    args.out.write_text(table, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
