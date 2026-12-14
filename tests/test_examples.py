"""Golden test: `fix --include-review` turns examples/before into examples/after, idempotently."""

import shutil
from pathlib import Path

from typer.testing import CliRunner

from semconv_migrate.cli import EXIT_CLEAN, app

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


def test_examples_fix_matches_golden(tmp_path: Path) -> None:
    work = tmp_path / "examples"
    shutil.copytree(ROOT / "examples" / "before", work)
    res = runner.invoke(app, ["fix", str(work), "--include-review"])
    assert res.exit_code == EXIT_CLEAN, res.output
    for expected in sorted((ROOT / "examples" / "after").iterdir()):
        actual = (work / expected.name).read_text(encoding="utf-8")
        assert actual == expected.read_text(encoding="utf-8"), expected.name

    again = runner.invoke(app, ["fix", str(work), "--include-review"])
    assert "Applied 0 change(s)" in again.output
