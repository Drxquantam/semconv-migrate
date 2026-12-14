"""End-to-end check with promtool: fixed rules on new-convention data behave like old rules on
old-convention data.

Given rules and a `promtool test rules` file written against the old conventions, this script

1. runs the tests against the original rules;
2. fixes a copy of the rules with semconv-migrate (safe and needs_review changes);
3. translates the test's input series and expected labels to the new conventions, independently
   of the query rewriter (series names, label names and `le` bucket bounds via the knowledge base);
4. runs the translated tests against the fixed rules.

Both runs must pass. Uses `promtool` from PATH, or the prom/prometheus Docker image.

    python scripts/promtool_e2e.py examples/before/alerts.yaml tests/e2e/alerts_test.yaml
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from semconv_migrate.engine.analyze import Options, format_number
from semconv_migrate.kb.index import (
    KBIndex,
    label_name,
    load_default,
    prometheus_name,
    unit_factor,
)
from semconv_migrate.kb.models import Verdict
from semconv_migrate.promql import ast
from semconv_migrate.promql.parser import parse
from semconv_migrate.rewrite import plan_file, write
from semconv_migrate.scan import scan

PROM_IMAGE = "prom/prometheus:v3.5.0"


class Translator:
    """Translate concrete series and labels from old to new conventions."""

    def __init__(self, index: KBIndex) -> None:
        self.index = index
        self.observed: dict[str, str] = {}

    def metric(self, name: str) -> tuple[str, str | None, float]:
        """New series name, its OTel metric name and the unit factor."""
        for m in self.index.series.get(name, []):
            targets, chain = self.index.final_metric(m.otel_name)
            if not chain:
                return name, m.otel_name, 1.0
            if chain[-1].verdict != Verdict.RENAMED or len(targets) != 1:
                continue
            new = self.index.latest_variant(targets[0])
            if new is None:
                continue
            base = prometheus_name(targets[0], new.unit, new.instrument, m.strategy)
            factor = unit_factor(m.variant.unit, new.unit) or 1.0
            return base + m.suffix, m.otel_name, factor
        return name, None, 1.0

    def label(self, label: str, otel_metric: str | None) -> str:
        for attr, strategy in self.index.attribute_labels.get(label, []):
            if not strategy.should_escape:
                continue
            targets, chain = self.index.final_attribute(attr, otel_metric)
            if chain and chain[-1].verdict == Verdict.RENAMED and len(targets) == 1:
                return label_name(targets[0], strategy)
        return label

    def labels(
        self, labels: dict[str, str], otel_metric: str | None, factor: float
    ) -> dict[str, str]:
        out: dict[str, str] = {}
        for k, v in labels.items():
            if k == "le" and factor != 1.0 and v != "+Inf":
                v = format_number(float(v) * factor)
            new = self.label(k, otel_metric)
            if self.observed.setdefault(k, new) != new:
                raise ValueError(f"label {k} maps to both {self.observed[k]} and {new}")
            out[new] = v
        return out

    def result_label(self, label: str) -> str:
        """Labels on rule results come from input series: reuse the mapping seen there."""
        return self.observed.get(label, label)

    def series(self, text: str) -> str:
        sel = parse(text)
        assert isinstance(sel, ast.Selector), text
        assert sel.name is not None
        labels = {m.label.value: m.value.value for m in sel.matchers}
        name, otel, factor = self.metric(sel.name.value)
        if name.endswith("_sum") and factor != 1.0:
            raise ValueError(f"scaling _sum values is not supported: {text}")
        return _render(name, self.labels(labels, otel, factor))


def _render(name: str, labels: dict[str, str]) -> str:
    inner = ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items())
    return f"{name}{{{inner}}}" if inner else name


def _escape(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"')


_LABELS_IN_EXPR = re.compile(r"^(?P<name>[A-Za-z_:][\w:]*)?(?P<rest>\{.*\})?$", re.S)


def translate_tests(doc: dict[str, Any], tr: Translator, rule_file: str) -> dict[str, Any]:
    doc["rule_files"] = [rule_file]
    for test in doc.get("tests", []):
        for s in test.get("input_series", []):
            s["series"] = tr.series(s["series"])
        for alert in test.get("alert_rule_test", []):
            for exp in alert.get("exp_alerts", []):
                exp["exp_labels"] = {tr.result_label(k): v
                                     for k, v in (exp.get("exp_labels") or {}).items()}  # fmt: skip
        for q in test.get("promql_expr_test", []):
            for exp in q.get("exp_samples", []):
                sel = parse(exp["labels"])
                assert isinstance(sel, ast.Selector)
                labels = {tr.result_label(m.label.value): m.value.value for m in sel.matchers}
                exp["labels"] = _render(sel.name.value if sel.name else "", labels)
    return doc


def promtool_cmd(workdir: Path) -> list[str]:
    exe = shutil.which("promtool")
    if exe:
        return [exe]
    if docker_runs_linux():
        # The image runs as `nobody`; run as the caller so the 0700 temp dir is readable.
        user = ["--user", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
        return ["docker", "run", "--rm", *user, "-v", f"{workdir}:/work", "-w", "/work",
                "--entrypoint", "promtool", PROM_IMAGE]  # fmt: skip
    raise SystemExit("promtool not found and no Docker engine running Linux containers")


def docker_runs_linux() -> bool:
    """True when a Docker engine that runs Linux containers is available."""
    if not shutil.which("docker"):
        return False
    res = subprocess.run(["docker", "info", "--format", "{{.OSType}}"],
                         capture_output=True, text=True, check=False)  # fmt: skip
    return res.returncode == 0 and res.stdout.strip() == "linux"


def run_promtool(workdir: Path, test_file: str) -> subprocess.CompletedProcess[str]:
    cmd = [*promtool_cmd(workdir), "test", "rules", test_file]
    return subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, check=False)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("rules", type=Path)
    ap.add_argument("tests", type=Path)
    args = ap.parse_args(argv)

    yaml = YAML()
    yaml.preserve_quotes = True
    index = load_default()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        shutil.copy(args.rules, work / "before.yaml")
        shutil.copy(args.rules, work / "after.yaml")

        _, scans = scan([work / "after.yaml"], index, Options())
        for fs in scans:
            plan = plan_file(fs, include_review=True, transition=False)
            if plan is not None:
                write(fs, plan)

        test_doc = yaml.load(args.tests.read_text(encoding="utf-8"))
        test_doc["rule_files"] = ["before.yaml"]
        with (work / "before_test.yaml").open("w", encoding="utf-8") as f:
            yaml.dump(test_doc, f)
        test_doc = yaml.load(args.tests.read_text(encoding="utf-8"))
        translated = translate_tests(test_doc, Translator(index), "after.yaml")
        with (work / "after_test.yaml").open("w", encoding="utf-8") as f:
            yaml.dump(translated, f)

        ok = True
        for name in ("before_test.yaml", "after_test.yaml"):
            res = run_promtool(work, name)
            status = "PASS" if res.returncode == 0 else "FAIL"
            print(f"{status} {name}")
            if res.returncode != 0:
                ok = False
                print(res.stdout + res.stderr)
                print((work / name).read_text(encoding="utf-8"))
                print((work / name.replace("_test", "")).read_text(encoding="utf-8"))
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
