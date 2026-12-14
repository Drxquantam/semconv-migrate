"""Render scan results: terminal, JSON, SARIF 2.1.0 and Markdown."""

from __future__ import annotations

import json
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from semconv_migrate import __version__
from semconv_migrate.engine.models import RULE_IDS, Confidence, FindingKind
from semconv_migrate.scan import Reported, ScanResult

REPO = "https://github.com/Drxquantam/semconv-migrate"
_STYLE = {Confidence.SAFE: "green", Confidence.REVIEW: "yellow", Confidence.MANUAL: "red"}
_RULE_TEXT = {
    FindingKind.METRIC_RENAME: "OpenTelemetry metric was renamed",
    FindingKind.LABEL_RENAME: "OpenTelemetry attribute (label) was renamed",
    FindingKind.LABEL_VALUE_CHANGE: "OpenTelemetry attribute value changed",
    FindingKind.UNIT_CHANGE: "Metric unit changed; thresholds need scaling",
    FindingKind.REMOVED: "OpenTelemetry metric or attribute was removed",
    FindingKind.AMBIGUOUS: "Replacement depends on context; manual migration needed",
}


def terminal(result: ScanResult, console: Console) -> None:
    if result.findings:
        table = Table(show_lines=False, header_style="bold")
        table.add_column("Location", overflow="fold")
        table.add_column("Level")
        table.add_column("Change", overflow="fold")
        table.add_column("Evidence", overflow="fold")
        for f in result.findings:
            change = f"{escape(f.old)} -> {escape(f.new)}" if f.new else escape(f.message)
            ev = f.evidence[0] if f.evidence else None
            evidence = f"{ev.release} {ev.file}:{ev.line}" if ev else ""
            table.add_row(
                f"{escape(f.file)}:{f.line}:{f.column}\n[dim]{escape(f.location)}[/dim]",
                f"[{_STYLE[f.confidence]}]{f.confidence.value}[/]",
                change,
                escape(evidence),
            )
        console.print(table)
    c = result.counts()
    console.print(
        f"Scanned {result.files_scanned} files, {result.queries} queries "
        f"({result.queries_unparsed} not PromQL or not parseable) against semconv "
        f"{result.kb_release}: [green]{c['safe']} safe[/], [yellow]{c['needs_review']} need "
        f"review[/], [red]{c['manual']} manual[/]."
    )
    for e in result.errors:
        console.print(f"[red]error[/] {escape(e.file)}: {escape(e.error)}")


def to_json(result: ScanResult) -> str:
    return result.model_dump_json(indent=2)


def to_sarif(result: ScanResult) -> str:
    rules = [
        {
            "id": RULE_IDS[k],
            "name": k.value,
            "shortDescription": {"text": _RULE_TEXT[k]},
            "helpUri": f"{REPO}#{k.value}",
        }
        for k in FindingKind
    ]
    level = {Confidence.SAFE: "warning", Confidence.REVIEW: "warning", Confidence.MANUAL: "note"}
    results: list[dict[str, Any]] = []
    for f in result.findings:
        evidence = "".join(f"\n- {e.release} {e.url}" for e in f.evidence)
        results.append(
            {
                "ruleId": f.rule_id,
                "level": level[f.confidence],
                "message": {"text": f"{f.message} [{f.confidence.value}]{evidence}"},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": f.file},
                            "region": {"startLine": f.line, "startColumn": f.column},
                        },
                        "logicalLocations": [{"fullyQualifiedName": f.location}],
                    }
                ],
                "partialFingerprints": {"semconvMigrate/v1": f.id},
                "properties": {
                    "confidence": f.confidence.value,
                    "kind": f.kind.value,
                    "old": f.old,
                    "new": f.new,
                },
            }
        )
    doc = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "semconv-migrate",
                        "version": __version__,
                        "informationUri": REPO,
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(doc, indent=2)


def to_markdown(result: ScanResult, applied: list[Reported] | None = None) -> str:
    c = result.counts()
    lines = [
        "## semconv-migrate report",
        "",
        f"Checked {result.queries} queries in {result.files_with_queries} files against "
        f"OpenTelemetry semantic conventions **{result.kb_release}**.",
        "",
        f"| Safe | Needs review | Manual |\n|---:|---:|---:|\n"
        f"| {c['safe']} | {c['needs_review']} | {c['manual']} |",
        "",
    ]
    if result.findings:
        lines += ["| File | Change | Level | Evidence |", "|---|---|---|---|"]
        for f in result.findings:
            change = f"`{f.old}` → `{f.new}`" if f.new else f.message
            ev = f.evidence[0] if f.evidence else None
            evtext = (
                f"[{ev.release} {ev.file.rsplit('/', 1)[-1]}:{ev.line}]({ev.url})" if ev else ""
            )
            lines.append(
                f"| `{f.file}:{f.line}` | {change.replace('|', '\\|')} | "
                f"{f.confidence.value} | {evtext} |"
            )
    if applied is not None:
        lines += ["", f"Applied {len(applied)} change(s)."]
    return "\n".join(lines) + "\n"
