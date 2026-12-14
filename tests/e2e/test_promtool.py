"""Fixed rules must behave on new-convention data like the original rules on old data."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _promtool_available() -> bool:
    if shutil.which("promtool"):
        return True
    if not shutil.which("docker"):
        return False
    res = subprocess.run(["docker", "info", "--format", "{{.OSType}}"],
                         capture_output=True, text=True, check=False)  # fmt: skip
    return res.returncode == 0 and res.stdout.strip() == "linux"


@pytest.mark.skipif(not _promtool_available(), reason="needs promtool or a running Docker")
def test_examples_alerts_behave_the_same_after_fix() -> None:
    res = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "promtool_e2e.py"),
         str(ROOT / "examples" / "before" / "alerts.yaml"),
         str(ROOT / "tests" / "e2e" / "alerts_test.yaml")],
        capture_output=True, text=True, check=False, timeout=600,
    )  # fmt: skip
    assert res.returncode == 0, res.stdout + res.stderr
    assert "PASS before_test.yaml" in res.stdout
    assert "PASS after_test.yaml" in res.stdout
