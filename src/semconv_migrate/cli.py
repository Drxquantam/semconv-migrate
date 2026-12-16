"""Command-line interface."""

from __future__ import annotations

import collections
import difflib
import sys
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from semconv_migrate import __version__
from semconv_migrate.engine.analyze import Options
from semconv_migrate.engine.models import Confidence
from semconv_migrate.kb.index import KBIndex, load_with
from semconv_migrate.live import LiveNamesError, read_names
from semconv_migrate.report import terminal, to_json, to_markdown, to_sarif
from semconv_migrate.rewrite import Mode, RewriteError, plan_file, unchanged_queries, write
from semconv_migrate.scan import scan

app = typer.Typer(
    name="semconv-migrate",
    help="Find and fix Grafana dashboards and Prometheus rules broken by OpenTelemetry renames.",
    no_args_is_help=True,
    add_completion=False,
)
kb_app = typer.Typer(help="Inspect or rebuild the rename knowledge base.", no_args_is_help=True)
app.add_typer(kb_app, name="kb")

EXIT_CLEAN, EXIT_FINDINGS, EXIT_ERROR = 0, 1, 2


class FailOn(StrEnum):
    safe = "safe"
    review = "review"
    any = "any"


class Format(StrEnum):
    text = "text"
    json = "json"
    sarif = "sarif"
    markdown = "markdown"


PathsArg = Annotated[list[Path] | None, typer.Argument(help="Files or directories (default: .)")]
KbOpt = Annotated[
    Path | None,
    typer.Option("--kb", help="Use this knowledge base JSON file instead of the bundled one."),
]
ExtraKbOpt = Annotated[
    list[Path] | None,
    typer.Option(
        "--extra-kb",
        help="Also use this knowledge base (e.g. an internal registry built with "
        "`kb build --registry`). Repeatable; later files win on conflicts.",
    ),
]


LiveMetricsOpt = Annotated[
    Path | None,
    typer.Option(
        "--live-metrics",
        help="Metric names your Prometheus has, to check which side of a rename is really sent: "
        "a saved /api/v1/label/__name__/values response, or one name per line.",
    ),
]
LiveLabelsOpt = Annotated[
    Path | None,
    typer.Option(
        "--live-labels",
        help="The same for label names: a saved /api/v1/labels response, or one name per line.",
    ),
]


def _options(live_metrics: Path | None, live_labels: Path | None) -> Options:
    try:
        return Options(
            live_metrics=read_names(live_metrics) if live_metrics else None,
            live_labels=read_names(live_labels) if live_labels else None,
        )
    except LiveNamesError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(EXIT_ERROR) from e


def _index(kb: Path | None, extra: list[Path] | None = None) -> KBIndex:
    return load_with(kb, extra or [])


def _console() -> Console:
    return Console(highlight=False, soft_wrap=False)


def _safe_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")


def _version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show version.")
    ] = False,
) -> None:
    """semconv-migrate: offline migrator for OpenTelemetry semantic-convention renames."""
    _safe_stdout()


@app.command("scan")
def scan_cmd(
    paths: PathsArg = None,
    json_out: Annotated[bool, typer.Option("--json", help="Output JSON.")] = False,
    sarif: Annotated[bool, typer.Option("--sarif", help="Output SARIF 2.1.0.")] = False,
    fmt: Annotated[Format, typer.Option("--format", help="Output format.")] = Format.text,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write report here.")
    ] = None,
    fail_on: Annotated[
        FailOn, typer.Option("--fail-on", help="Exit 1 on findings at this level or above.")
    ] = FailOn.any,
    kb: KbOpt = None,
    extra_kb: ExtraKbOpt = None,
    live_metrics: LiveMetricsOpt = None,
    live_labels: LiveLabelsOpt = None,
) -> None:
    """Report queries affected by semantic-convention renames."""
    options = _options(live_metrics, live_labels)
    index = _index(kb, extra_kb)
    result, _ = scan(paths or [Path(".")], index, options)
    if json_out:
        fmt = Format.json
    if sarif:
        fmt = Format.sarif
    text = {Format.json: to_json, Format.sarif: to_sarif, Format.markdown: to_markdown}.get(fmt)
    if text is not None:
        rendered = text(result)
        if output:
            output.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered + ("" if rendered.endswith("\n") else "\n"))
    else:
        terminal(result, _console())
        if output:
            output.write_text(to_markdown(result), encoding="utf-8")
    levels = {
        FailOn.safe: {Confidence.SAFE},
        FailOn.review: {Confidence.SAFE, Confidence.REVIEW},
        FailOn.any: set(Confidence),
    }[fail_on]
    if result.errors:
        raise typer.Exit(EXIT_ERROR)
    if any(f.confidence in levels for f in result.findings):
        raise typer.Exit(EXIT_FINDINGS)
    raise typer.Exit(EXIT_CLEAN)


@app.command()
def fix(
    paths: PathsArg = None,
    include_review: Annotated[
        bool,
        typer.Option(
            "--include-review", help="Also apply needs_review changes (unit/threshold scaling)."
        ),
    ] = False,
    transition: Annotated[
        bool,
        typer.Option(
            "--transition",
            help="Rewrite queries as `(old) or (new)` so they work during the coexistence period.",
        ),
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the diff without writing files.")
    ] = False,
    kb: KbOpt = None,
    extra_kb: ExtraKbOpt = None,
    live_metrics: LiveMetricsOpt = None,
    live_labels: LiveLabelsOpt = None,
) -> None:
    """Rewrite affected queries in place (safe changes only, unless --include-review)."""
    options = _options(live_metrics, live_labels)
    index = _index(kb, extra_kb)
    console = _console()
    result, scans = scan(paths or [Path(".")], index, options)
    changed = 0
    applied = 0
    failed = False
    left: dict[Mode, list[str]] = {Mode.MANUAL: [], Mode.NOT_SENT: []}
    for fs in scans:
        for mode, sites in unchanged_queries(fs, include_review, transition).items():
            left[mode].extend(f"{fs.display}: {s.location}" for s in sites)
        try:
            plan = plan_file(fs, include_review, transition)
        except RewriteError as e:
            console.print(f"[red]skipped[/] {e}")
            failed = True
            continue
        if plan is None:
            continue
        changed += 1
        applied += len(plan.applied)
        if dry_run:
            diff = difflib.unified_diff(
                fs.text.splitlines(keepends=True),
                plan.new_text.splitlines(keepends=True),
                fromfile=f"a/{fs.display}",
                tofile=f"b/{fs.display}",
            )
            sys.stdout.writelines(diff)
        else:
            write(fs, plan)
    verb = "Would apply" if dry_run else "Applied"
    remaining = collections.Counter(f.confidence.value for f in result.findings)
    console.print(
        f"{verb} {applied} change(s) in {changed} file(s). Findings before fixing: "
        f"{remaining['safe']} safe, {remaining['needs_review']} need review, "
        f"{remaining['manual']} manual."
    )
    reasons = {
        Mode.MANUAL: "because part of each needs a manual change (see `scan` for the manual "
        "findings) or its new unit cannot be worked out",
        Mode.NOT_SENT: "because something they need is still sent only under the old name, so "
        "they work today",
    }
    for mode, locations in left.items():
        if locations:
            n = len(locations)
            console.print(f"Left {n} quer{'y' if n == 1 else 'ies'} unchanged {reasons[mode]}:")
            for location in locations:
                console.print(f"  {location}")
    if changed and not transition and live_metrics is None:
        console.print(
            "Renamed queries return no data until your services send the new names. Pass "
            "--live-metrics to check what they send, or --transition to keep both names."
        )
    if not include_review and remaining["needs_review"]:
        console.print("Re-run with --include-review to also apply unit and threshold changes.")
    if failed or result.errors:
        raise typer.Exit(EXIT_ERROR)


@app.command()
def explain(
    finding_id: str,
    paths: PathsArg = None,
    kb: KbOpt = None,
    extra_kb: ExtraKbOpt = None,
) -> None:
    """Explain one finding (by the id shown in JSON/SARIF output) with its evidence."""
    index = _index(kb, extra_kb)
    result, _ = scan(paths or [Path(".")], index)
    for f in result.findings:
        if f.id == finding_id:
            console = _console()
            console.print(f"[bold]{f.rule_id} {f.kind.value}[/] ({f.confidence.value})")
            console.print(f"{f.file}:{f.line}:{f.column}  {f.location}")
            console.print(f.message)
            console.print(f"\nQuery:\n  {f.expr.strip()}")
            if f.evidence:
                console.print("\nEvidence:")
                for e in f.evidence:
                    console.print(
                        f"  - {e.source.value} {e.release} {e.file}:{e.line}\n    {e.url}"
                    )
                    if e.text:
                        console.print(f"    {e.text.strip()[:200]}")
            raise typer.Exit(EXIT_CLEAN)
    typer.echo(f"No finding with id {finding_id}", err=True)
    raise typer.Exit(EXIT_ERROR)


@kb_app.command("info")
def kb_info(kb: KbOpt = None, extra_kb: ExtraKbOpt = None) -> None:
    """Show which semconv releases the bundled data covers."""
    index = _index(kb, extra_kb)
    k = index.kb
    verdicts = collections.Counter(f"{r.kind.value}/{r.verdict.value}" for r in k.renames)
    typer.echo(
        f"semantic-conventions {k.releases[0]} .. {k.latest_release} "
        f"({len(k.releases)} releases, commit {k.latest_commit[:12]})"
    )
    if extra_kb:
        typer.echo(f"with {index.label}")
    typer.echo(
        f"{len(k.metrics)} metrics, {len(k.attributes)} attributes, {len(k.renames)} renames"
    )
    for key, n in sorted(verdicts.items()):
        typer.echo(f"  {key}: {n}")


@kb_app.command("build")
def kb_build(
    out: Annotated[Path, typer.Option("--out", help="Where to write the knowledge base JSON.")],
    repo: Annotated[
        Path | None,
        typer.Option(
            "--semconv-repo", help="Local clone of open-telemetry/semantic-conventions with tags."
        ),
    ] = None,
    registry: Annotated[
        Path | None,
        typer.Option(
            "--registry",
            help="Local git repository of an internal registry in semconv YAML format. "
            "Use the result with --extra-kb.",
        ),
    ] = None,
    model_dir: Annotated[
        str, typer.Option("--model-dir", help="Registry YAML folder inside the repository.")
    ] = "model",
    tags: Annotated[
        str | None,
        typer.Option(
            "--tags",
            help="Glob of release tags; the version is the X.Y.Z at the end of the tag name "
            "(default: v* for --semconv-repo, every tag for --registry). With --registry and "
            "no matching tag, the current commit is used.",
        ),
    ] = None,
    repo_url: Annotated[
        str | None,
        typer.Option(
            "--repo-url",
            help="Web URL for evidence links (default: the repository's origin remote).",
        ),
    ] = None,
    name: Annotated[
        str, typer.Option("--name", help="Short name shown in reports, e.g. acme.")
    ] = "",
) -> None:
    """Build a knowledge base from upstream semantic conventions or an internal registry
    (local git repository, no network)."""
    from semconv_migrate.kb.build import BuildConfig, build, origin_url
    from semconv_migrate.kb.build import write as write_kb

    if (repo is None) == (registry is None):
        typer.echo("Give exactly one of --semconv-repo or --registry.", err=True)
        raise typer.Exit(EXIT_ERROR)
    if registry is not None:
        config = BuildConfig(
            model_dir=model_dir, tag_glob=tags or "*", since=None,
            repo_url=repo_url or origin_url(registry), name=name,
        )  # fmt: skip
        source = registry
    else:
        assert repo is not None
        config = BuildConfig(model_dir=model_dir, tag_glob=tags or "v*", name=name)
        source = repo
    try:
        kb, report = build(source, config)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(EXIT_ERROR) from e
    write_kb(kb, out)
    if registry is not None and kb.latest_release == kb.latest_commit[:12]:
        typer.echo(f"No release tags matched {config.tag_glob!r}: read the current commit.")
    typer.echo(
        f"Wrote {out}: {len(report.releases)} releases, {report.renames} renames, "
        f"{len(report.skipped)} guide rows skipped"
    )
    for row in report.skipped:
        typer.echo(f"  skipped {row}")
