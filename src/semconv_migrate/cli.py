"""Command-line entry point. Commands are stubs until their stage lands."""

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from semconv_migrate import __version__

app = typer.Typer(
    name="semconv-migrate",
    help="Find and fix Grafana dashboards and Prometheus rules broken by OpenTelemetry renames.",
    no_args_is_help=True,
)
kb_app = typer.Typer(help="Inspect or rebuild the rename knowledge base.", no_args_is_help=True)
app.add_typer(kb_app, name="kb")

EXIT_CLEAN, EXIT_FINDINGS, EXIT_ERROR = 0, 1, 2


class FailOn(StrEnum):
    safe = "safe"
    review = "review"
    any = "any"


def _not_implemented(command: str) -> None:
    typer.echo(f"`{command}` is not implemented yet.", err=True)
    raise typer.Exit(EXIT_ERROR)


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


@app.command()
def scan(
    path: Annotated[Path, typer.Argument()] = Path("."),
    json_out: Annotated[bool, typer.Option("--json")] = False,
    sarif: Annotated[bool, typer.Option("--sarif")] = False,
    fail_on: Annotated[FailOn, typer.Option("--fail-on")] = FailOn.any,
) -> None:
    """Report queries affected by semantic-convention renames."""
    _not_implemented("scan")


@app.command()
def fix(
    path: Annotated[Path, typer.Argument()] = Path("."),
    include_review: Annotated[bool, typer.Option("--include-review")] = False,
    transition: Annotated[bool, typer.Option("--transition")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Rewrite affected queries in place."""
    _not_implemented("fix")


@app.command()
def explain(finding_id: str) -> None:
    """Explain a finding (opt-in LLM, your own API key)."""
    _not_implemented("explain")


@kb_app.command("info")
def kb_info() -> None:
    """Show which semconv versions the bundled data covers."""
    _not_implemented("kb info")


@kb_app.command("build")
def kb_build() -> None:
    """Rebuild the knowledge base from upstream releases."""
    _not_implemented("kb build")
