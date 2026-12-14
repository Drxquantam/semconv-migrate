"""Apply selected findings to files: exact-span edits, verified before anything is written."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

from semconv_migrate.engine.analyze import apply_edits
from semconv_migrate.engine.models import Confidence, Edit, Finding
from semconv_migrate.extract.sites import Site, SiteKind, extract
from semconv_migrate.extract.textmap import DecodeError, encode, to_parent
from semconv_migrate.promql.check import CheckError, parse_checked
from semconv_migrate.scan import FileScan


class RewriteError(ValueError):
    """A rewrite could not be applied or failed verification; the file is left unchanged."""


@dataclass
class FilePlan:
    display: str
    new_text: str
    changed_sites: dict[str, tuple[str, str]] = field(default_factory=dict)  # location -> old,new
    applied: list[Finding] = field(default_factory=list)


def select(findings: list[Finding], include_review: bool) -> list[Finding]:
    allowed = {Confidence.SAFE} | ({Confidence.REVIEW} if include_review else set())
    return [f for f in findings if f.confidence in allowed and f.edits]


def _transition(site: Site, edits: list[Edit]) -> list[Edit]:
    expr = site.expr
    start = len(expr) - len(expr.lstrip())
    end = len(expr.rstrip())
    body = expr[start:end]
    shifted = [e.model_copy(update={"start": e.start - start, "end": e.end - start}) for e in edits]
    new_body = apply_edits(body, shifted)
    return [Edit(start=start, end=end, old=body, new=f"({body}) or ({new_body})")]


def held_sites(fs: FileScan) -> list[Site]:
    """Queries left unchanged because part of them needs a manual change.

    Applying only the automatic part could turn a query that is merely outdated into one that
    returns wrong results (e.g. a renamed metric still filtered on a label that no longer
    exists), so such a query, its legend and its panel unit are left as they are.
    """
    held: list[Site] = []
    for site, _res, findings in fs.results:
        if site.kind in (SiteKind.PROMQL, SiteKind.VARIABLE_QUERY) and any(
            f.confidence == Confidence.MANUAL for f in findings
        ):
            held.append(site)
    held_ids = {id(s) for s in held}
    for site, _res, _findings in fs.results:
        if any(id(s) in held_ids for s in site.sources):
            held.append(site)
    for s in list(held):
        held.extend(s.linked)
    return held


def plan_file(fs: FileScan, include_review: bool, transition: bool) -> FilePlan | None:
    """Compute the new file text; raise RewriteError if any edit cannot be made exactly."""
    raw_edits: list[tuple[int, int, str]] = []
    plan = FilePlan(fs.display, fs.text)
    held = {id(s) for s in held_sites(fs)}
    for site, _res, findings in fs.results:
        if id(site) in held:
            continue
        chosen = select(findings, include_review)
        if not chosen:
            continue
        if not site.writable:
            continue
        edits = [e for f in chosen for e in f.edits]
        if transition and site.kind == SiteKind.PROMQL:
            edits = _transition(site, edits)
        elif transition:
            continue
        try:
            new_expr = apply_edits(site.expr, edits)
        except ValueError as err:
            raise RewriteError(f"{fs.display}: {site.location}: {err}") from err
        assert site.layers is not None
        for ed in edits:
            try:
                text = encode(site.layers, ed.new)
            except DecodeError as err:
                raise RewriteError(f"{fs.display}: {site.location}: {err}") from err
            raw_edits.append(
                (to_parent(site.layers, ed.start), to_parent(site.layers, ed.end), text)
            )
        plan.changed_sites[site.location] = (site.expr, new_expr)
        plan.applied.extend(chosen)
    if not raw_edits:
        return None
    raw_edits.sort()
    for (_s1, e1, _), (s2, _e2, _) in itertools.pairwise(raw_edits):
        if s2 < e1:
            raise RewriteError(f"{fs.display}: overlapping edits at offset {s2}")
    text = fs.text
    for s, e, t in reversed(raw_edits):
        text = text[:s] + t + text[e:]
    plan.new_text = text
    verify_plan(fs, plan)
    return plan


def verify_plan(fs: FileScan, plan: FilePlan) -> None:
    """Re-extract the rewritten text and check every changed site reads back as intended."""
    try:
        sites = {s.location: s for s in _all_sites(extract(fs.display, plan.new_text))}
    except (ValueError, DecodeError) as e:
        raise RewriteError(f"{fs.display}: rewritten file no longer parses: {e}") from e
    for location, (_old, expected) in plan.changed_sites.items():
        site = sites.get(location)
        if site is None or site.expr != expected:
            raise RewriteError(f"{fs.display}: {location}: rewritten text did not read back")
        if site.kind == SiteKind.PROMQL:
            try:
                parse_checked(site.expr)
            except CheckError as e:
                raise RewriteError(
                    f"{fs.display}: {location}: invalid PromQL after fix: {e}"
                ) from e
    before = {s.location: s.expr for s in _all_sites(fs.sites)}
    for location, expr in before.items():
        if location in plan.changed_sites:
            continue
        after = sites.get(location)
        if after is None or after.expr != expr:
            raise RewriteError(f"{fs.display}: {location}: unrelated query changed")


def _all_sites(sites: list[Site]) -> list[Site]:
    out: list[Site] = []
    for s in sites:
        out.append(s)
        out.extend(s.linked)
    return out


def write(fs: FileScan, plan: FilePlan) -> None:
    raw = fs.path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    data = plan.new_text.encode("utf-8")
    fs.path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + data)
