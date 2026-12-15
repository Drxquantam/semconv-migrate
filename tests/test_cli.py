import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from semconv_migrate import __version__
from semconv_migrate.cli import EXIT_CLEAN, EXIT_FINDINGS, app
from tests.engine.conftest import make_kb

runner = CliRunner()

DASHBOARD = {
    "title": "HTTP",
    "uid": "abc",
    "panels": [
        {
            "title": "p99",
            "type": "timeseries",
            "targets": [
                {
                    "expr": "histogram_quantile(0.99, sum by (le, http_method) "
                    "(rate(http_server_duration_milliseconds_bucket[$__rate_interval]))) > 500",
                    "legendFormat": "{{http_method}}",
                }
            ],
        },
        {
            "title": "logs",
            "datasource": {"type": "loki"},
            "targets": [{"expr": 'rate({app="x"} |= "http_server_duration" [5m])'}],
        },
    ],
    "templating": {
        "list": [
            {
                "name": "method",
                "type": "query",
                "query": "label_values(http_server_duration_milliseconds_count, http_method)",
            }
        ]
    },
}

RULES = """\
groups:
  - name: http
    rules:
      - alert: SlowRequests
        expr: |
          histogram_quantile(0.99,
            sum by (le, http_method) (rate(http_server_duration_milliseconds_bucket[5m]))) > 500
        annotations:
          summary: "Slow {{ $labels.http_method }}"
      - record: job:db_pool:sum
        expr: sum by (job) (db_client_connections_usage)
"""


@pytest.fixture
def kb_file(tmp_path: Path) -> Path:
    p = tmp_path / "kb.json"
    p.write_text(make_kb().model_dump_json(), encoding="utf-8")
    return p


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "dash.json").write_text(json.dumps(DASHBOARD, indent=2), encoding="utf-8")
    (root / "rules.yaml").write_text(RULES, encoding="utf-8")
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "data": {"http.json": json.dumps(DASHBOARD)},
    }
    import ruamel.yaml

    y = ruamel.yaml.YAML()
    with (root / "configmap.yaml").open("w", encoding="utf-8") as f:
        y.dump(cm, f)
    (root / "unrelated.yaml").write_text("a: 1\n", encoding="utf-8")
    return root


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_scan_json_reports_findings(repo: Path, kb_file: Path) -> None:
    result = runner.invoke(app, ["scan", str(repo), "--kb", str(kb_file), "--json"])
    assert result.exit_code == EXIT_FINDINGS, result.output
    data = json.loads(result.output)
    files = {f["file"] for f in data["findings"]}
    assert files == {"dash.json", "rules.yaml", "configmap.yaml"}
    olds = {(f["file"], f["old"]) for f in data["findings"]}
    assert ("dash.json", "http_server_duration_milliseconds_bucket") in olds
    assert ("rules.yaml", "db_client_connections_usage") in olds
    assert ("dash.json", "http_method") in olds
    assert all(f["evidence"] for f in data["findings"])
    assert not any("loki" in f["location"] or "panels[1]" in f["location"] for f in
                   data["findings"])  # fmt: skip


def test_scan_sarif_is_valid_shape(repo: Path, kb_file: Path) -> None:
    result = runner.invoke(app, ["scan", str(repo), "--kb", str(kb_file), "--sarif"])
    sarif = json.loads(result.output)
    assert sarif["version"] == "2.1.0"
    res = sarif["runs"][0]["results"]
    assert res
    assert all(r["locations"][0]["physicalLocation"]["region"]["startLine"] >= 1
                       for r in res)  # fmt: skip


def test_fix_safe_then_clean(repo: Path, kb_file: Path) -> None:
    before = (repo / "rules.yaml").read_text(encoding="utf-8")
    dry = runner.invoke(app, ["fix", str(repo), "--kb", str(kb_file), "--dry-run"])
    assert dry.exit_code == EXIT_CLEAN, dry.output
    assert "+++ b/rules.yaml" in dry.output
    assert (repo / "rules.yaml").read_text(encoding="utf-8") == before

    done = runner.invoke(app, ["fix", str(repo), "--kb", str(kb_file), "--include-review"])
    assert done.exit_code == EXIT_CLEAN, done.output
    rules = (repo / "rules.yaml").read_text(encoding="utf-8")
    assert "db_client_connection_count" in rules
    assert "http_server_request_duration_seconds_bucket" in rules
    assert "> 0.5" in rules
    assert "$labels.http_request_method" in rules
    dash = json.loads((repo / "dash.json").read_text(encoding="utf-8"))
    target = dash["panels"][0]["targets"][0]
    assert "http_server_request_duration_seconds_bucket" in target["expr"]
    assert "[$__rate_interval]" in target["expr"]
    assert target["legendFormat"] == "{{http_request_method}}"
    panels = DASHBOARD["panels"]
    assert isinstance(panels, list)
    assert dash["panels"][1] == panels[1]
    cm = (repo / "configmap.yaml").read_text(encoding="utf-8")
    assert "http_server_request_duration_seconds_bucket" in cm

    again = runner.invoke(app, ["fix", str(repo), "--kb", str(kb_file), "--include-review"])
    assert "Applied 0 change(s)" in again.output
    rescan = runner.invoke(app, ["scan", str(repo), "--kb", str(kb_file), "--fail-on", "review"])
    assert rescan.exit_code == EXIT_CLEAN, rescan.output


def test_fix_transition_keeps_old_query(repo: Path, kb_file: Path) -> None:
    result = runner.invoke(app, ["fix", str(repo / "rules.yaml"), "--kb", str(kb_file),
                                 "--transition"])  # fmt: skip
    assert result.exit_code == EXIT_CLEAN, result.output
    rules = (repo / "rules.yaml").read_text(encoding="utf-8")
    assert "(sum by (job) (db_client_connections_usage)) or (sum by (job) " in rules
    again = runner.invoke(app, ["fix", str(repo / "rules.yaml"), "--kb", str(kb_file),
                                "--transition"])  # fmt: skip
    assert "Applied 0 change(s)" in again.output, again.output


def test_explain_by_id(repo: Path, kb_file: Path) -> None:
    data = json.loads(
        runner.invoke(app, ["scan", str(repo), "--kb", str(kb_file), "--json"]).output
    )
    fid = data["findings"][0]["id"]
    out = runner.invoke(app, ["explain", fid, str(repo), "--kb", str(kb_file)])
    assert out.exit_code == EXIT_CLEAN
    assert "Evidence" in out.output


def test_kb_info(kb_file: Path) -> None:
    out = runner.invoke(app, ["kb", "info", "--kb", str(kb_file)])
    assert out.exit_code == EXIT_CLEAN
    assert "renames" in out.output


def test_fix_leaves_queries_with_manual_findings_unchanged(tmp_path: Path, kb_file: Path) -> None:
    rules = tmp_path / "rules.yaml"
    text = (
        "groups:\n  - name: g\n    rules:\n"
        "      - alert: A\n"
        "        expr: sum by (net_peer_name) "
        "(rate(rpc_server_duration_milliseconds_count[5m])) > 1\n"
        "      - alert: B\n"
        "        expr: sum(db_client_connections_usage) > 1\n"
    )
    rules.write_text(text, encoding="utf-8")
    res = runner.invoke(app, ["fix", str(rules), "--kb", str(kb_file), "--include-review"])
    assert res.exit_code == EXIT_CLEAN, res.output
    out = rules.read_text(encoding="utf-8")
    assert "rpc_server_duration_milliseconds_count" in out
    assert "db_client_connection_count" in out
    assert "Left 1 query unchanged" in res.output


def test_scan_with_extra_kb_finds_internal_and_upstream_renames(
    tmp_path: Path, kb_file: Path
) -> None:
    from tests.kb.test_merge import acme_kb

    extra = tmp_path / "acme-kb.json"
    extra.write_text(acme_kb().model_dump_json(), encoding="utf-8")
    rules = tmp_path / "rules.yaml"
    rules.write_text(
        "groups:\n  - name: g\n    rules:\n"
        "      - alert: Slow\n"
        "        expr: histogram_quantile(0.9, sum by (le) "
        "(rate(acme_checkout_duration_seconds_bucket[5m]))) > 2\n"
        "      - alert: Pool\n"
        "        expr: sum(db_client_connections_usage) > 1\n",
        encoding="utf-8",
    )
    res = runner.invoke(
        app, ["scan", str(rules), "--kb", str(kb_file), "--extra-kb", str(extra), "--json"]
    )
    assert res.exit_code == EXIT_FINDINGS, res.output
    data = json.loads(res.output)
    news = {f["new"] for f in data["findings"]}
    assert "acme_checkout_request_duration_seconds_bucket" in news
    assert "db_client_connection_count" in news
    assert data["kb_release"] == "v1.0.0 + acme 2.0.0"


def test_kb_build_custom_registry_cli(tmp_path: Path) -> None:
    import shutil

    from tests.kb.test_build import ACME, ACME_DEP, _git

    if shutil.which("git") is None:
        pytest.skip("git not available")
    repo = tmp_path / "conv"
    (repo / "model").mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "model" / "checkout.yaml").write_text(ACME.format(extra=ACME_DEP), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "x")
    _git(repo, "tag", "conventions-2.0.0")
    _git(repo, "remote", "add", "origin", "git@github.com:acme/conventions.git")
    out = tmp_path / "acme.json"
    res = runner.invoke(
        app, ["kb", "build", "--registry", str(repo), "--name", "acme", "--out", str(out)]
    )
    assert res.exit_code == EXIT_CLEAN, res.output
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["name"] == "acme"
    assert data["semconv_repository"] == "https://github.com/acme/conventions"
    assert [r["old"] for r in data["renames"]] == ["acme.checkout.duration"]
    res = runner.invoke(app, ["kb", "info", "--extra-kb", str(out)])
    assert "acme conventions-2.0.0" in res.output
