from typer.testing import CliRunner

from semconv_migrate import __version__
from semconv_migrate.cli import EXIT_ERROR, app

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_unimplemented_commands_exit_with_error_code() -> None:
    for args in (["scan"], ["fix"], ["explain", "x"], ["kb", "info"], ["kb", "build"]):
        assert runner.invoke(app, args).exit_code == EXIT_ERROR
