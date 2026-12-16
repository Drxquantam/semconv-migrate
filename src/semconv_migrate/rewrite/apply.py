"""Apply selected findings to files: exact-span edits, verified before anything is written."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from enum import StrEnum

from semconv_migrate.engine.analyze import apply_edits, transition_query
from semconv_migrate.engine.models import Confidence, Edit, ExprResult, Finding, Seen
from semconv_migrate.extract.sites import Site, SiteKind, extract
from semconv_migrate.extract.textmap import DecodeError, encode, to_parent
from semconv_migrate.promql.check import CheckError, parse_checked
from semconv_migrate.scan import FileScan

QUERY_KINDS = (SiteKind.PROMQL, SiteKind.VARIABLE_QUERY)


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


def _transition(site: Site, res: ExprResult, chosen: list[Finding]) -> list[Edit] | None:
    """One edit turning the query into `(old) or (new)`; None if the units may not match."""
    expr = site.expr
    start = len(expr) - len(expr.lstrip())
    end = len(expr.rstrip())
    body = expr[start:end]
    shifted = [
        e.model_copy(update={"start": e.start - start, "end": e.end - start})
        for f in chosen
        for e in f.edits
    ]
    # Unit changes are never safe, so safe-only edits leave the values as they were.
    scale = res.result_scale if any(f.confidence == Confidence.REVIEW for f in chosen) else 1.0
    new = transition_query(body, shifted, scale)
    return None if new is None else [Edit(start=start, end=end, old=body, new=new)]


class Mode(StrEnum):
    """What `fix` does with a query."""

    RENAME = "rename"
    BOTH = "both"  # `(old) or (new)`
    MANUAL = "manual"  # unchanged: part of it needs a manual change
    NOT_SENT = "not_sent"  # unchanged: the new name is not sent yet


UNCHANGED = {Mode.MANUAL, Mode.NOT_SENT}


def site_modes(fs: FileScan, include_review: bool, transition: bool) -> dict[int, Mode]:
    """How to handle each site, by `id(site)`.

    A query is left unchanged as a whole when part of it needs a manual change: applying only
    the automatic part could turn a query that is merely outdated into one that returns wrong
    results (e.g. a renamed metric still filtered on a label that no longer exists). The same
    goes for a query whose old name is the only one sent. Its legend and its panel unit follow
    the query.
    """
    modes: dict[int, Mode] = {}
    rescaled: set[int] = set()
    for site, res, findings in fs.results:
        if site.kind not in QUERY_KINDS:
            continue
        chosen = select(findings, include_review)
        seen = {f.seen for f in findings}
        mode = Mode.RENAME
        if any(f.confidence == Confidence.MANUAL for f in findings):
            mode = Mode.MANUAL
        elif chosen and transition:
            mode = Mode.BOTH
        elif chosen and Seen.OLD in seen:
            mode = Mode.NOT_SENT
        elif chosen and Seen.BOTH in seen:
            mode = Mode.BOTH
        if mode == Mode.BOTH and site.kind == SiteKind.PROMQL and not _transition(
            site, res, chosen
        ):  # fmt: skip
            mode = Mode.MANUAL
        modes[id(site)] = mode
        if res.result_scale != 1.0 and any(f.confidence == Confidence.REVIEW for f in chosen):
            rescaled.add(id(site))
    for site, _res, _findings in fs.results:
        if site.kind != SiteKind.PANEL_UNIT:
            continue
        # A panel has one unit: rescale all of its queries or none of them.
        ids = [id(s) for s in site.sources]
        kept = {modes[i] for i in ids if i in modes} - {Mode.RENAME}
        if not kept:
            continue
        reason = Mode.NOT_SENT if Mode.NOT_SENT in kept else Mode.MANUAL
        for i in ids:
            if modes.get(i) == Mode.RENAME and i in rescaled:
                modes[i] = reason
        modes[id(site)] = reason
    for site in fs.sites:
        for linked in site.linked:
            if id(site) in modes:
                modes[id(linked)] = modes[id(site)]
    return modes


def unchanged_queries(
    fs: FileScan, include_review: bool, transition: bool
) -> dict[Mode, list[Site]]:
    """Affected queries that `fix` leaves as they are, by reason."""
    modes = site_modes(fs, include_review, transition)
    return {
        mode: [
            s for s, _res, _f in fs.results if s.kind in QUERY_KINDS and modes.get(id(s)) == mode
        ]
        for mode in (Mode.MANUAL, Mode.NOT_SENT)
    }


def plan_file(fs: FileScan, include_review: bool, transition: bool) -> FilePlan | None:
    """Compute the new file text; raise RewriteError if any edit cannot be made exactly."""
    raw_edits: list[tuple[int, int, str]] = []
    plan = FilePlan(fs.display, fs.text)
    modes = site_modes(fs, include_review, transition)
    for site, res, findings in fs.results:
        mode = modes.get(id(site), Mode.BOTH if transition else Mode.RENAME)
        if mode in UNCHANGED:
            continue
        chosen = select(findings, include_review)
        if not chosen:
            continue
        if not site.writable:
            continue
        edits = [e for f in chosen for e in f.edits]
        if mode == Mode.BOTH:
            both = _transition(site, res, chosen) if site.kind == SiteKind.PROMQL else None
            if both is None:
                continue  # legends, variables and panel units keep following the old name
            edits = both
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
