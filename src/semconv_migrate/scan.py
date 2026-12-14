"""Scan files: extract query sites, analyse them, and produce reportable findings with edits."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field

from semconv_migrate import __version__
from semconv_migrate.discover import discover
from semconv_migrate.engine.analyze import Options, analyze
from semconv_migrate.engine.models import Confidence, Edit, ExprResult, Finding, FindingKind
from semconv_migrate.extract.sites import Site, SiteKind, extract
from semconv_migrate.kb.index import KBIndex
from semconv_migrate.kb.models import Evidence


class Reported(BaseModel):
    """A finding located in a file, as shown in reports."""

    id: str
    rule_id: str
    kind: FindingKind
    confidence: Confidence
    message: str
    old: str
    new: str | None
    file: str
    location: str
    line: int
    column: int
    container: str
    title: str | None
    expr: str
    fixable: bool
    evidence: list[Evidence] = Field(default_factory=list)


class FileError(BaseModel):
    file: str
    error: str


class ScanResult(BaseModel):
    tool_version: str = __version__
    kb_release: str
    files_scanned: int = 0
    files_with_queries: int = 0
    queries: int = 0
    queries_unparsed: int = 0
    findings: list[Reported] = Field(default_factory=list)
    errors: list[FileError] = Field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out = {c.value: 0 for c in Confidence}
        for f in self.findings:
            out[f.confidence.value] += 1
        return out


@dataclass
class SiteEdit:
    site: Site
    edits: list[Edit]
    findings: list[Finding]


@dataclass
class FileScan:
    path: Path
    display: str
    text: str
    sites: list[Site] = field(default_factory=list)
    results: list[tuple[Site, ExprResult, list[Finding]]] = field(default_factory=list)


_LABEL_VALUES = re.compile(
    r"^(?P<pre>\s*label_values\(\s*)(?P<sel>.+?)(?P<mid>\s*,\s*)(?P<label>[\w.]+)(?P<post>\s*\)\s*)$",
    re.S,
)
_QUERY_RESULT = re.compile(r"^(?P<pre>\s*query_result\()(?P<q>.*)(?P<post>\)\s*)$", re.S)


def analyze_site(site: Site, index: KBIndex, options: Options) -> tuple[ExprResult, list[Finding]]:
    """Analyse a site; returns the expression result and findings in site-expression coordinates."""
    if site.kind == SiteKind.PROMQL:
        res = analyze(site.expr, index, options)
        return res, res.findings
    if site.kind == SiteKind.VARIABLE_QUERY:
        m = _QUERY_RESULT.match(site.expr)
        if m:
            res = analyze(m.group("q"), index, options)
            return res, [_shift(f, m.start("q")) for f in res.findings]
        m = _LABEL_VALUES.match(site.expr)
        if m:
            prefix = "count by ("
            label, sel = m.group("label"), m.group("sel")
            synthetic = f"{prefix}{label}) ({sel})"
            res = analyze(synthetic, index, options)
            out: list[Finding] = []
            for f in res.findings:
                mapped = _remap(
                    f,
                    [
                        (len(prefix), len(prefix) + len(label), m.start("label")),
                        (
                            len(prefix) + len(label) + 3,
                            len(prefix) + len(label) + 3 + len(sel),
                            m.start("sel"),
                        ),
                    ],
                )
                if mapped is not None:
                    out.append(mapped)
            return res, out
    return ExprResult(expr=site.expr, error="not a query"), []


def _shift(f: Finding, delta: int) -> Finding:
    return f.model_copy(
        update={
            "start": f.start + delta,
            "end": f.end + delta,
            "edits": [
                e.model_copy(update={"start": e.start + delta, "end": e.end + delta})
                for e in f.edits
            ],
        }
    )


def _remap(f: Finding, segments: list[tuple[int, int, int]]) -> Finding | None:
    def one(pos: int, end: int) -> tuple[int, int] | None:
        for s, e, target in segments:
            if s <= pos and end <= e:
                return target + pos - s, target + end - s
        return None

    span = one(f.start, f.end)
    if span is None:
        return None
    edits: list[Edit] = []
    for e in f.edits:
        m = one(e.start, e.end)
        if m is None:
            return None
        edits.append(e.model_copy(update={"start": m[0], "end": m[1]}))
    return f.model_copy(update={"start": span[0], "end": span[1], "edits": edits})


def template_findings(
    site: Site, label_map: dict[str, str], source: list[Finding]
) -> list[Finding]:
    """Label references in legends and alert templates that follow renamed labels."""
    out: list[Finding] = []
    evidence = {f.old: f for f in source if f.kind == FindingKind.LABEL_RENAME}
    for old, new in label_map.items():
        if site.kind == SiteKind.LEGEND:
            pattern = re.compile(r"(\{\{\s*)(" + re.escape(old) + r")(\s*\}\})")
        else:
            pattern = re.compile(
                r"((?:\$labels|\.Labels)\.)(" + re.escape(old) + r")\b"
                r"|(index\s+(?:\$labels|\.Labels)\s+\")(" + re.escape(old) + r")(\")"
            )
        for m in pattern.finditer(site.expr):
            g = 2 if m.group(2) is not None else 4
            src = evidence.get(old)
            out.append(
                Finding(
                    kind=FindingKind.LABEL_RENAME,
                    confidence=src.confidence if src else Confidence.SAFE,
                    old=old,
                    new=new,
                    start=m.start(g),
                    end=m.end(g),
                    message=f"Template refers to renamed label `{old}`; use `{new}`",
                    rename_ids=src.rename_ids if src else [],
                    evidence=src.evidence if src else [],
                    edits=[Edit(start=m.start(g), end=m.end(g), old=old, new=new)],
                )
            )
    return out


def scan_file(path: Path, display: str, index: KBIndex, options: Options) -> FileScan:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    fs = FileScan(path, display, text)
    fs.sites = extract(display, text)
    for site in fs.sites:
        res, findings = analyze_site(site, index, options)
        all_findings = list(findings)
        for linked in site.linked:
            extra = template_findings(linked, res.label_map, findings)
            if extra:
                fs.results.append((linked, ExprResult(expr=linked.expr), extra))
        fs.results.append((site, res, all_findings))
    return fs


def _line_col(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    col = offset - (text.rfind("\n", 0, offset) + 1) + 1
    return line, col


def report(fs: FileScan, site: Site, f: Finding) -> Reported:
    off = site.raw_offset(f.start)
    if off is None:
        first = site.expr.strip().splitlines()[0] if site.expr.strip() else ""
        found = fs.text.find(first) if first else -1
        off = max(found, 0)
    line, col = _line_col(fs.text, off)
    location = f"{site.location}"
    return Reported(
        id=f.fingerprint(fs.display, location),
        rule_id=f.rule_id,
        kind=f.kind,
        confidence=f.confidence,
        message=f.message,
        old=f.old,
        new=f.new,
        file=fs.display,
        location=location,
        line=line,
        column=col,
        container=site.container,
        title=site.title,
        expr=site.expr,
        fixable=bool(f.edits) and site.writable,
        evidence=f.evidence,
    )


def scan(
    paths: list[Path], index: KBIndex, options: Options | None = None
) -> tuple[ScanResult, list[FileScan]]:
    """Scan files under `paths`."""
    options = options or Options()
    result = ScanResult(kb_release=index.kb.latest_release)
    scans: list[FileScan] = []
    for path, display in discover(paths):
        result.files_scanned += 1
        try:
            fs = scan_file(path, display, index, options)
        except (ValueError, UnicodeDecodeError, RecursionError) as e:
            if path.suffix.lower() == ".json" or "groups" in _peek(path) or "panels" in _peek(path):
                result.errors.append(FileError(file=display, error=str(e).splitlines()[0][:300]))
            continue
        except Exception as e:
            result.errors.append(FileError(file=display, error=f"{type(e).__name__}: {e}"[:300]))
            continue
        if not fs.sites:
            continue
        result.files_with_queries += 1
        scans.append(fs)
        for site, res, findings in fs.results:
            if site.kind in (SiteKind.PROMQL, SiteKind.VARIABLE_QUERY):
                result.queries += 1
                if res.error is not None:
                    result.queries_unparsed += 1
            for f in findings:
                result.findings.append(report(fs, site, f))
    return result, scans


def _peek(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:4096]
    except OSError:
        return ""
