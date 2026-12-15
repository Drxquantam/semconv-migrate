"""Build the rename knowledge base from a local clone of semantic-conventions, or of an
internal registry written in the same YAML format.

Reads the registry YAML of every tagged release (v1.21.0 and later for upstream) and the
non-normative migration guides of the latest release. Every fact records the release, file and
line it came from. Rows the parser cannot classify are reported, never guessed.
"""

from __future__ import annotations

import io
import re
import subprocess
import tarfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from semconv_migrate.kb.models import (
    AttributeInfo,
    Evidence,
    KnowledgeBase,
    MetricVariant,
    Rename,
    RenameKind,
    Source,
    Verdict,
)

REPO_URL = "https://github.com/open-telemetry/semantic-conventions"
MIN_RELEASE = (1, 21, 0)
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)$")
INSTRUMENTS = {"counter", "updowncounter", "gauge", "histogram"}


@dataclass(frozen=True)
class BuildConfig:
    """Where the registry lives in the repository and how its releases are tagged.

    The defaults describe open-telemetry/semantic-conventions. For an internal registry, set
    `since=None` to read every tagged release (or the current commit when there are no tags) and
    `repo_url` to where evidence links should point (None: no links).
    """

    model_dir: str = "model"
    tag_glob: str = "v*"
    since: tuple[int, int, int] | None = MIN_RELEASE
    repo_url: str | None = REPO_URL
    name: str = ""


def _version(tag: str) -> tuple[int, int, int] | None:
    m = _VERSION_RE.search(tag)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def _url(base: str | None, release: str, file: str, line: int) -> str:
    return f"{base}/blob/{release}/{file}#L{line}" if base else ""


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def list_releases(repo: Path, config: BuildConfig | None = None) -> list[str]:
    """Release tags matching the config, oldest first."""
    config = config or BuildConfig()
    tags = _git(repo, "tag", "--list", config.tag_glob).decode().split()
    versioned = [(v, t) for t in tags if (v := _version(t)) is not None]
    if config.since is not None:
        versioned = [(v, t) for v, t in versioned if v >= config.since]
    return [t for _v, t in sorted(versioned)]


_SCP_REMOTE = re.compile(r"^[\w.-]+@([\w.-]+):(?!//)(.+)$")


def normalize_remote(remote: str) -> str | None:
    """Web URL of a git remote (scp-style, ssh:// or https://), without credentials or `.git`."""
    remote = remote.strip()
    m = _SCP_REMOTE.match(remote)
    if m:
        host, path = m.group(1), m.group(2)
    else:
        m2 = re.match(r"^(?:https?|ssh|git)://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+)$", remote)
        if not m2:
            return None
        host, path = m2.group(1), m2.group(2)
    path = path.strip("/").removesuffix(".git")
    return f"https://{host}/{path}" if path else None


def origin_url(repo: Path) -> str | None:
    try:
        return normalize_remote(_git(repo, "remote", "get-url", "origin").decode())
    except subprocess.CalledProcessError:
        return None


def read_files(repo: Path, tag: str, paths: Iterable[str]) -> dict[str, str]:
    """Read text files under `paths` at `tag` via `git archive`."""
    present = [p for p in paths if _git(repo, "ls-tree", "--name-only", tag, p.rstrip("/")).strip()]
    if not present:
        return {}
    data = _git(repo, "archive", "--format=tar", tag, *present)
    out: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar.getmembers():
            if member.isfile():
                fh = tar.extractfile(member)
                assert fh is not None
                out[member.name] = fh.read().decode("utf-8")
    return out


# -- deprecation text -----------------------------------------------------------------------

_STRICT_RENAME = re.compile(
    r"^(?:deprecated,?\s*)?(?:replaced by|use|renamed to|deprecated in favou?r of)\s+"
    r"`([^`]+)`(?:\s+(?:attribute|metric))?(?:\s+instead)?"
    r"(?:\s+with unit `[^`]+`|\s+\(\w+\)|,\s+which has moved to .*)?\.?$",
    re.IGNORECASE,
)
_CONDITIONAL_HINTS = (
    " spans",
    " span ",
    " when ",
    "depending",
    " if ",
    " on server",
    " on client",
    " side",
)


@dataclass(frozen=True)
class Deprecation:
    verdict: Verdict
    targets: list[str]
    note: str


def classify_text(text: str) -> Deprecation:
    """Classify a free-text deprecation note. Only an exact single-target phrase is a rename."""
    note = " ".join(text.split())
    if note.count("`") % 2:
        return Deprecation(Verdict.UNCLEAR, [], note)
    targets = re.findall(r"`([^`]+)`", note)
    low = note.lower()
    m = _STRICT_RENAME.match(note)
    if m:
        return Deprecation(Verdict.RENAMED, [m.group(1)], note)
    if low.startswith("moved to") and not targets:
        return Deprecation(Verdict.MOVED, [], note)
    if (low.startswith("split") or re.match(r"^replaced by `[^`]+` and `[^`]+`\.?$", low)) and len(
        targets
    ) > 1:
        return Deprecation(Verdict.SPLIT, targets, note)
    if targets and any(h in f" {low} " for h in _CONDITIONAL_HINTS):
        return Deprecation(Verdict.CONDITIONAL, targets, note)
    if not targets and ("no replacement" in low or "removed" in low or "obsolete" in low):
        return Deprecation(Verdict.REMOVED, [], note)
    return Deprecation(Verdict.UNCLEAR, targets, note)


def classify_deprecation(raw: Any, brief: str) -> Deprecation:
    """Normalise the three historical deprecation formats of semconv YAML."""
    if isinstance(raw, dict):
        reason = str(raw.get("reason", ""))
        note = " ".join(str(raw.get("note", "")).split())
        if reason == "renamed" and raw.get("renamed_to"):
            return Deprecation(Verdict.RENAMED, [str(raw["renamed_to"])], note)
        if reason == "obsoleted":
            if note:
                d = classify_text(note)
                if d.verdict in (Verdict.SPLIT, Verdict.CONDITIONAL, Verdict.MOVED):
                    return d
            return Deprecation(Verdict.REMOVED, [], note)
        return classify_text(note) if note else Deprecation(Verdict.UNCLEAR, [], reason)
    if isinstance(raw, str) and raw.strip():
        return classify_text(raw)
    return classify_text(brief)


# -- registry YAML --------------------------------------------------------------------------


@dataclass
class _Def:
    file: str
    line: int
    deprecation: Deprecation | None
    unit: str = ""
    instrument: str = ""


@dataclass
class _Release:
    tag: str
    attributes: dict[str, _Def] = field(default_factory=dict)
    metrics: dict[str, _Def] = field(default_factory=dict)


def _line(node: Any) -> int:
    lc = getattr(node, "lc", None)
    return int(lc.line) + 1 if lc is not None else 0


def scan_registry(tag: str, files: dict[str, str]) -> _Release:
    """Collect attribute and metric definitions (with deprecations) from one release."""
    yaml = YAML(typ="rt")
    rel = _Release(tag)
    for path, text in sorted(files.items()):
        if not path.endswith((".yaml", ".yml")):
            continue
        try:
            doc = yaml.load(text)
        except YAMLError:
            continue
        if not isinstance(doc, dict):
            continue
        for group in doc.get("groups") or []:
            if not isinstance(group, dict):
                continue
            prefix = group.get("prefix")
            gtype = group.get("type")
            if gtype == "metric" and group.get("metric_name"):
                dep = None
                if group.get("deprecated") or group.get("stability") == "deprecated":
                    dep = classify_deprecation(group.get("deprecated"), str(group.get("brief", "")))
                rel.metrics[str(group["metric_name"])] = _Def(
                    path, _line(group), dep, str(group.get("unit", "")),
                    str(group.get("instrument", "")),
                )  # fmt: skip
            for attr in group.get("attributes") or []:
                if not isinstance(attr, dict) or "id" not in attr:
                    continue
                key = f"{prefix}.{attr['id']}" if prefix else str(attr["id"])
                dep = None
                if attr.get("deprecated") or attr.get("stability") == "deprecated":
                    dep = classify_deprecation(attr.get("deprecated"), str(attr.get("brief", "")))
                previous = rel.attributes.get(key)
                if previous is None or (dep is not None and previous.deprecation is None):
                    rel.attributes[key] = _Def(path, _line(attr), dep)
    return rel


# -- migration guides -----------------------------------------------------------------------

_ARROW = re.compile(r"\s*(?:&rarr;|→|->)\s*")
_TICKS = re.compile(r"`([^`]+)`")
_TYPE_IN_CELL = re.compile(r"\(type:\s*`?(\w+)`?\)|\b(gauge|counter|updowncounter|histogram)\b")
_BRACES = re.compile(r"\{([a-z_]+(?:,[a-z_]+)+)\}")


@dataclass
class GuideRow:
    file: str
    line: int
    section: str
    old: list[str]
    new: list[str]
    old_type: str | None = None
    new_type: str | None = None
    text: str = ""


@dataclass
class GuideSection:
    file: str
    heading: str
    line: int
    name_rows: list[GuideRow] = field(default_factory=list)
    table_rows: list[GuideRow] = field(default_factory=list)
    unit: tuple[str, str, int] | None = None


def _cell_names(cell: str) -> tuple[list[str], str | None]:
    names = [n for n in _TICKS.findall(cell) if n not in INSTRUMENTS]
    t = _TYPE_IN_CELL.search(cell)
    mtype = (t.group(1) or t.group(2)) if t else None
    expanded: list[str] = []
    for n in names:
        b = _BRACES.search(n)
        if b:
            expanded.extend(n[: b.start()] + part + n[b.end() :] for part in b.group(1).split(","))
        else:
            expanded.append(n)
    return expanded, mtype


def _add_rows(
    sec: GuideSection,
    skipped: list[str],
    path: str,
    lineno: int,
    line: str,
    left: tuple[list[str], str | None],
    right: tuple[list[str], str | None],
) -> None:
    (old, old_t), (new, new_t) = left, right
    if len(old) == 1 and new:
        sec.table_rows.append(GuideRow(path, lineno, sec.heading, old, new, old_t, new_t, line))
    elif len(old) > 1 and len(old) == len(new) and "{" in line:
        for o, n in zip(old, new, strict=True):
            sec.table_rows.append(GuideRow(path, lineno, sec.heading, [o], [n], old_t, new_t, line))
    else:
        skipped.append(f"{path}:{lineno}: {line}")


def parse_guide(path: str, text: str) -> tuple[list[GuideSection], list[str]]:
    """Split a migration guide into sections with their rename rows; return skipped rows too."""
    sections: list[GuideSection] = []
    skipped: list[str] = []
    cur = GuideSection(path, "", 0)
    sections.append(cur)
    in_table = False
    header_old = False
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line.startswith("#"):
            cur = GuideSection(path, line.lstrip("#").strip(), lineno)
            sections.append(cur)
            in_table = False
            continue
        bullet = re.match(r"^- \*\*(Name|Unit)\*\*:\s*(.*)$", line)
        if bullet:
            parts = _ARROW.split(bullet.group(2), maxsplit=1)
            if len(parts) == 2:
                old_n, new_n = _TICKS.findall(parts[0]), _TICKS.findall(parts[1])
                if bullet.group(1) == "Name" and len(old_n) == 1 and new_n:
                    cur.name_rows.append(GuideRow(path, lineno, cur.heading, old_n, new_n,
                                                  text=line))  # fmt: skip
                elif bullet.group(1) == "Unit" and len(old_n) == 1 and len(new_n) == 1:
                    cur.unit = (old_n[0], new_n[0], lineno)
            continue
        if not line.startswith("|"):
            in_table = False
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not in_table:
            in_table = True
            header_old = cells[0].lower().startswith(("old", "v1.")) and len(cells) >= 2
            continue
        if set(line) <= set("|-: "):
            continue
        first = cells[0]
        if _ARROW.search(first) and "`" in first:
            left, right = _ARROW.split(first, maxsplit=1)
            _add_rows(cur, skipped, path, lineno, line, _cell_names(left), _cell_names(right))
        elif header_old and len(cells) >= 2 and "`" in first and "`" in cells[1]:
            _add_rows(cur, skipped, path, lineno, line, _cell_names(first), _cell_names(cells[1]))
    return sections, skipped


# -- assembly -------------------------------------------------------------------------------


@dataclass
class BuildReport:
    releases: list[str]
    renames: int
    skipped: list[str]


def _instrument_from_guide(t: str | None) -> str | None:
    return t if t in INSTRUMENTS else None


def build(repo: Path, config: BuildConfig | None = None) -> tuple[KnowledgeBase, BuildReport]:
    """Build the knowledge base from a registry repository with release tags."""
    config = config or BuildConfig()
    base = config.repo_url
    releases = list_releases(repo, config)
    if releases:
        refs = releases
        commit = _git(repo, "rev-list", "-n", "1", releases[-1]).decode().strip()
    elif config.since is None:
        commit = _git(repo, "rev-parse", "HEAD").decode().strip()
        releases, refs = [commit[:12]], [commit]
    else:
        since = ".".join(map(str, config.since))
        raise ValueError(f"no release tags matching {config.tag_glob} >= {since} in {repo}")
    latest = releases[-1]

    scanned = [
        scan_registry(tag, read_files(repo, ref, [config.model_dir]))
        for tag, ref in zip(releases, refs, strict=True)
    ]

    metrics: dict[str, list[MetricVariant]] = {}
    attributes: dict[str, AttributeInfo] = {}
    for rel in scanned:
        for name, d in rel.metrics.items():
            variants = metrics.setdefault(name, [])
            if variants and variants[-1].unit == d.unit and variants[-1].instrument == d.instrument:
                variants[-1].last_release = rel.tag
                variants[-1].evidence = Evidence(
                    source=Source.REGISTRY, release=rel.tag, file=d.file, line=d.line,
                    url=_url(base, rel.tag, d.file, d.line), text=f"unit: {d.unit}",
                )  # fmt: skip
            else:
                variants.append(MetricVariant(
                    unit=d.unit, instrument=d.instrument, first_release=rel.tag,
                    last_release=rel.tag,
                    evidence=Evidence(source=Source.REGISTRY, release=rel.tag, file=d.file,
                                      line=d.line, url=_url(base, rel.tag, d.file, d.line),
                                      text=f"unit: {d.unit}"),
                ))  # fmt: skip
        for key in rel.attributes:
            info = attributes.get(key)
            if info is None:
                attributes[key] = AttributeInfo(first_release=rel.tag, last_release=rel.tag)
            else:
                info.last_release = rel.tag

    renames: dict[tuple[RenameKind, str], Rename] = {}

    def registry_rename(kind: RenameKind, name: str, defs: list[tuple[str, _Def]]) -> None:
        dep_defs = [(tag, d) for tag, d in defs if d.deprecation is not None]
        if not dep_defs:
            return
        last_tag, last = defs[-1]
        if last_tag == latest and last.deprecation is None:
            return  # deprecated once, but active again in the latest release
        tag, d = dep_defs[-1]
        assert d.deprecation is not None
        ev = Evidence(source=Source.REGISTRY, release=tag, file=d.file, line=d.line,
                      url=_url(base, tag, d.file, d.line), text=d.deprecation.note)  # fmt: skip
        renames[(kind, name)] = Rename(
            id=f"{kind.value}:{name}", kind=kind, old=name, new=d.deprecation.targets,
            verdict=d.deprecation.verdict, deprecated_in=dep_defs[0][0], note=d.deprecation.note,
            evidence=[ev],
        )  # fmt: skip

    attr_defs: dict[str, list[tuple[str, _Def]]] = {}
    metric_defs: dict[str, list[tuple[str, _Def]]] = {}
    for rel in scanned:
        for key, d in rel.attributes.items():
            attr_defs.setdefault(key, []).append((rel.tag, d))
        for name, d in rel.metrics.items():
            metric_defs.setdefault(name, []).append((rel.tag, d))
    for key, defs in attr_defs.items():
        registry_rename(RenameKind.ATTRIBUTE, key, defs)
    for name, defs in metric_defs.items():
        registry_rename(RenameKind.METRIC, name, defs)

    guide_files = {
        p: t for p, t in read_files(repo, refs[-1], ["docs/non-normative"]).items()
        if p.endswith("-migration.md")
    }  # fmt: skip
    skipped: list[str] = []
    for path, text in sorted(guide_files.items()):
        sections, sk = parse_guide(path, text)
        skipped.extend(sk)
        for sec in sections:
            _apply_section(sec, latest, base, metrics, attributes, renames, skipped)

    for r in renames.values():
        if r.kind == RenameKind.METRIC:
            _fill_units(r, metrics)
    _scope_short_attributes(renames, metrics, skipped, config.model_dir)

    kb = KnowledgeBase(
        name=config.name, semconv_repository=base or "", releases=releases, latest_release=latest,
        latest_commit=commit, metrics=dict(sorted(metrics.items())),
        attributes=dict(sorted(attributes.items())),
        renames=sorted(renames.values(), key=lambda r: r.id),
    )  # fmt: skip
    return kb, BuildReport(releases, len(kb.renames), skipped)


def source_namespace(file: str, model_dir: str = "model") -> str | None:
    """Namespace a source file is about: model/db/... -> db, docs/.../k8s-migration.md -> k8s."""
    prefix = model_dir.strip("/").split("/")
    parts = file.split("/")
    if parts[: len(prefix)] == prefix and len(parts) > len(prefix) + 1:
        return parts[len(prefix)]
    name = parts[-1]
    if name.endswith("-migration.md"):
        return name.removesuffix("-migration.md").split("-")[0]
    return None


def _scope_short_attributes(
    renames: dict[tuple[RenameKind, str], Rename],
    metrics: dict[str, list[MetricVariant]],
    skipped: list[str],
    model_dir: str = "model",
) -> None:
    """Un-namespaced attribute names (`state`, `direction`) are generic: limit each rename to
    metrics of the namespace its source describes, never apply it to every metric."""
    names = set(metrics)
    for r in renames.values():
        if r.kind == RenameKind.METRIC:
            names.add(r.old)
            names.update(r.new)
    for key, r in list(renames.items()):
        if r.kind != RenameKind.ATTRIBUTE or r.scope_metrics or "." in r.old:
            continue
        ns = source_namespace(r.evidence[0].file, model_dir) if r.evidence else None
        scope = sorted(n for n in names if ns and n.startswith(f"{ns}."))
        del renames[key]
        if not scope:
            where = f"{r.evidence[0].file}:{r.evidence[0].line}: " if r.evidence else ""
            skipped.append(f"{where}unscoped short name `{r.old}`")
            continue
        r.id = f"attribute:{r.old}@{ns}"
        r.scope_metrics = scope
        renames[(RenameKind.ATTRIBUTE, r.id)] = r


def _guide_evidence(release: str, base: str | None, row: GuideRow) -> Evidence:
    return Evidence(source=Source.MIGRATION_GUIDE, release=release, file=row.file, line=row.line,
                    url=_url(base, release, row.file, row.line), text=row.text)  # fmt: skip


def _apply_section(
    sec: GuideSection,
    release: str,
    base: str | None,
    metrics: dict[str, list[MetricVariant]],
    attributes: dict[str, AttributeInfo],
    renames: dict[tuple[RenameKind, str], Rename],
    skipped: list[str],
) -> None:
    value_heading = re.match(r"^`([\w.]+)` values$", sec.heading)
    metric_rows: list[GuideRow] = list(sec.name_rows)
    attr_rows: list[GuideRow] = []
    for row in sec.table_rows:
        if value_heading:
            continue
        names = row.old + row.new
        is_metric = (
            row.old_type is not None or row.new_type is not None or any(n in metrics for n in names)
        )
        (metric_rows if is_metric else attr_rows).append(row)
    if value_heading:
        attr = value_heading.group(1)
        for row in sec.table_rows:
            if len(row.new) != 1:
                skipped.append(f"{row.file}:{row.line}: {row.text}")
                continue
            key = (RenameKind.ATTRIBUTE_VALUE, f"{attr}={row.old[0]}")
            renames[key] = Rename(
                id=f"attribute_value:{attr}={row.old[0]}", kind=RenameKind.ATTRIBUTE_VALUE,
                old=row.old[0], new=row.new, verdict=Verdict.RENAMED, attribute=attr,
                evidence=[_guide_evidence(release, base, row)],
            )  # fmt: skip
        return

    scope: list[str] = []
    for row in metric_rows:
        old = row.old[0]
        verdict = Verdict.RENAMED if len(row.new) == 1 else Verdict.SPLIT
        ev = _guide_evidence(release, base, row)
        key = (RenameKind.METRIC, old)
        existing = renames.get(key)
        if existing is not None:
            existing.evidence.append(ev)
            if not existing.new or (
                existing.verdict == Verdict.UNCLEAR and verdict == Verdict.RENAMED
            ):
                existing.new, existing.verdict = row.new, verdict
        else:
            renames[key] = Rename(id=f"metric:{old}", kind=RenameKind.METRIC, old=old,
                                  new=row.new, verdict=verdict, evidence=[ev])  # fmt: skip
        r = renames[key]
        if row.old_type and not r.old_instrument:
            r.old_instrument = _instrument_from_guide(row.old_type)
        if row.new_type and not r.new_instrument:
            r.new_instrument = _instrument_from_guide(row.new_type)
        if sec.unit is not None:
            r.old_unit, r.new_unit = sec.unit[0], sec.unit[1]
            unit_row = GuideRow(row.file, sec.unit[2], sec.heading, [], [], text="Unit change")
            r.evidence.append(_guide_evidence(release, base, unit_row))
            _add_guide_unit_variant(old, sec.unit[0], r, metrics, release, base, unit_row)
        scope.extend([old, *row.new])

    for row in attr_rows:
        old = row.old[0]
        if "<" in old or "{" in old:
            skipped.append(f"{row.file}:{row.line}: template attribute: {row.text}")
            continue
        known = old in attributes or any(n in attributes for n in row.new)
        if not scope and "." not in old and not known:
            skipped.append(f"{row.file}:{row.line}: unscoped short name: {row.text}")
            continue
        verdict = Verdict.RENAMED if len(row.new) == 1 else Verdict.SPLIT
        if " and " in row.text.split("|")[1] and len(row.new) > 1:
            verdict = Verdict.SPLIT
        ev = _guide_evidence(release, base, row)
        if scope:
            key = (RenameKind.ATTRIBUTE, f"{old}@{','.join(sorted(set(scope)))}")
            renames[key] = Rename(
                id=f"attribute:{old}@{sec.heading}", kind=RenameKind.ATTRIBUTE, old=old,
                new=row.new, verdict=verdict, scope_metrics=sorted(set(scope)), evidence=[ev],
            )  # fmt: skip
            continue
        gkey = (RenameKind.ATTRIBUTE, old)
        existing = renames.get(gkey)
        if existing is not None:
            existing.evidence.append(ev)
        else:
            renames[gkey] = Rename(id=f"attribute:{old}", kind=RenameKind.ATTRIBUTE, old=old,
                                   new=row.new, verdict=verdict, evidence=[ev])  # fmt: skip


def _add_guide_unit_variant(
    name: str, unit: str, r: Rename, metrics: dict[str, list[MetricVariant]], release: str,
    base: str | None, row: GuideRow,
) -> None:  # fmt: skip
    variants = metrics.setdefault(name, [])
    if any(v.unit == unit for v in variants):
        return
    instrument = variants[0].instrument if variants else (r.old_instrument or "")
    variants.insert(0, MetricVariant(
        unit=unit, instrument=instrument, first_release="pre-" + (variants[0].first_release
                                                                  if variants else release),
        last_release="pre-" + (variants[0].first_release if variants else release),
        evidence=_guide_evidence(release, base, row),
    ))  # fmt: skip


def _fill_units(r: Rename, metrics: dict[str, list[MetricVariant]]) -> None:
    old_v = metrics.get(r.old)
    if old_v:
        r.old_unit = r.old_unit or old_v[-1].unit
        r.old_instrument = r.old_instrument or old_v[-1].instrument
    if len(r.new) == 1:
        new_v = metrics.get(r.new[0])
        if new_v:
            r.new_unit = r.new_unit if r.new_unit is not None else new_v[-1].unit
            r.new_instrument = r.new_instrument or new_v[-1].instrument


def write(kb: KnowledgeBase, out: Path) -> None:
    out.write_text(kb.model_dump_json(indent=1, exclude_defaults=True) + "\n",
                   encoding="utf-8", newline="\n")  # fmt: skip
