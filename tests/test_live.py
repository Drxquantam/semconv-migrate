"""Fixing with knowledge of which names the services really send (--live-metrics/--live-labels)."""

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from semconv_migrate.cli import EXIT_ERROR, app
from semconv_migrate.engine.analyze import Options, analyze, apply_edits
from semconv_migrate.engine.models import Seen
from semconv_migrate.kb.index import KBIndex
from semconv_migrate.kb.models import RenameKind
from semconv_migrate.live import LiveNamesError, read_names
from tests.engine.conftest import make_kb, rename, variant

runner = CliRunner()

OLD_POOL = "db_client_connections_usage"
NEW_POOL = "db_client_connection_count"
OLD_P99 = "histogram_quantile(0.99, rate(rpc_server_duration_milliseconds_bucket[5m]))"
NEW_P99 = "histogram_quantile(0.99, rate(rpc_server_call_duration_seconds_bucket[5m]))"


@pytest.fixture
def kb_file(tmp_path: Path) -> Path:
    p = tmp_path / "kb.json"
    p.write_text(make_kb().model_dump_json(), encoding="utf-8")
    return p


def names(tmp_path: Path, *values: str, file: str = "names.json") -> str:
    p = tmp_path / file
    p.write_text(json.dumps({"status": "success", "data": list(values)}), encoding="utf-8")
    return str(p)


def fix(tmp_path: Path, kb_file: Path, exprs: list[str], *args: str, unit: str = "") -> tuple[
    list[str], str, str
]:  # fmt: skip
    """Run `fix --include-review`; return the queries, the panel unit and the output."""
    dash = tmp_path / "dash.json"
    panel: dict[str, object] = {
        "title": "p",
        "type": "timeseries",
        "fieldConfig": {"defaults": {"unit": unit}} if unit else {},
        "targets": [{"expr": e, "legendFormat": "{{http_method}}"} for e in exprs],
    }
    dash.write_text(
        json.dumps({"title": "d", "uid": "d", "panels": [panel], "templating": {"list": []}}),
        encoding="utf-8",
    )
    res = runner.invoke(
        app, ["fix", str(dash), "--kb", str(kb_file), "--include-review", *args]
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    out = json.loads(dash.read_text(encoding="utf-8"))["panels"][0]
    new_unit = out["fieldConfig"].get("defaults", {}).get("unit", "")
    text = re.sub(r"\s+", " ", res.output)
    return [t["expr"] for t in out["targets"]], new_unit, text


# -- reading the files -----------------------------------------------------------------------


def test_read_names_from_prometheus_json_and_plain_text(tmp_path: Path) -> None:
    js = tmp_path / "a.json"
    js.write_text('{"status":"success","data":["up","a_total"]}', encoding="utf-8")
    txt = tmp_path / "b.txt"
    txt.write_text("up\r\n\n# comment\n  http.server.duration \n", encoding="utf-8")
    assert read_names(js) == {"up", "a_total"}
    assert read_names(txt) == {"up", "http.server.duration"}


@pytest.mark.parametrize(
    "content",
    [
        '{"status":"error","errorType":"bad_data","error":"nope"}',
        '{"status":"success","data":[]}',
        '{"status":"success","data":[{"__name__":"up"}]}',
        "{broken",
        "<html><body>login</body></html>",
        "",
    ],
)
def test_unusable_files_are_rejected(tmp_path: Path, content: str) -> None:
    p = tmp_path / "x"
    p.write_text(content, encoding="utf-8")
    with pytest.raises(LiveNamesError):
        read_names(p)


def test_cli_rejects_unusable_file(tmp_path: Path, kb_file: Path) -> None:
    empty = tmp_path / "x.json"
    empty.write_text("", encoding="utf-8")
    for cmd in ("scan", "fix"):
        for opt in ("--live-metrics", "--live-labels"):
            res = runner.invoke(app, [cmd, str(tmp_path), "--kb", str(kb_file), opt, str(empty)])
            assert res.exit_code == EXIT_ERROR
            assert "x.json" in res.output.replace("\n", "")


# -- metrics ---------------------------------------------------------------------------------


def test_only_old_name_is_sent_so_the_query_is_left_alone(tmp_path: Path, kb_file: Path) -> None:
    """The opentelemetry-demo case: semconv renamed the metric, the Collector did not yet."""
    out, _, text = fix(tmp_path, kb_file, [OLD_POOL], "--live-metrics", names(tmp_path, OLD_POOL))
    assert out == [OLD_POOL]
    assert "still sent only under the old name" in text


def test_only_new_name_is_sent_so_the_query_is_renamed(tmp_path: Path, kb_file: Path) -> None:
    out, _, _ = fix(tmp_path, kb_file, [OLD_POOL], "--live-metrics", names(tmp_path, NEW_POOL))
    assert out == [NEW_POOL]


def test_both_names_are_sent_so_the_query_reads_both(tmp_path: Path, kb_file: Path) -> None:
    live = names(tmp_path, OLD_POOL, NEW_POOL)
    out, _, _ = fix(tmp_path, kb_file, [OLD_POOL], "--live-metrics", live)
    assert out == [f"({OLD_POOL}) or ({NEW_POOL})"]
    again, _, _ = fix(tmp_path, kb_file, out, "--live-metrics", live)
    assert again == out


def test_neither_name_is_sent_falls_back_to_the_rename(tmp_path: Path, kb_file: Path) -> None:
    out, _, _ = fix(tmp_path, kb_file, [OLD_POOL], "--live-metrics", names(tmp_path, "up"))
    assert out == [NEW_POOL]


def test_one_unswitched_metric_keeps_the_whole_query(tmp_path: Path, kb_file: Path) -> None:
    expr = f"{OLD_POOL} / http_server_duration_milliseconds_count"
    live = names(tmp_path, OLD_POOL, "http_server_request_duration_seconds_count")
    out, _, _ = fix(tmp_path, kb_file, [expr], "--live-metrics", live)
    assert out == [expr]


def test_transition_can_still_prepare_for_a_future_switch(tmp_path: Path, kb_file: Path) -> None:
    out, _, _ = fix(
        tmp_path, kb_file, [OLD_POOL], "--transition", "--live-metrics", names(tmp_path, OLD_POOL)
    )
    assert out == [f"({OLD_POOL}) or ({NEW_POOL})"]


def test_fix_without_live_names_suggests_checking(tmp_path: Path, kb_file: Path) -> None:
    _, _, text = fix(tmp_path, kb_file, [OLD_POOL])
    assert "--live-metrics" in text
    assert "--transition" in text
    _, _, text = fix(tmp_path, kb_file, [OLD_POOL], "--transition")
    assert "--live-metrics" not in text


# -- units -----------------------------------------------------------------------------------


def test_transition_returns_one_unit(tmp_path: Path, kb_file: Path) -> None:
    out, unit, _ = fix(tmp_path, kb_file, [OLD_P99], "--transition", unit="ms")
    assert out == [f"({OLD_P99}) or (({NEW_P99}) * 1000)"]
    assert unit == "ms"
    again, _, text = fix(tmp_path, kb_file, out, "--transition", unit="ms")
    assert again == out
    assert "Applied 0" in text


def test_transition_leaves_unknown_scale_alone(tmp_path: Path, kb_file: Path) -> None:
    expr = "rate(rpc_server_duration_milliseconds_sum[5m]) ^ 2"
    out, _, _ = fix(tmp_path, kb_file, [expr], "--transition")
    assert out == [expr]


def test_panel_never_mixes_units(tmp_path: Path, kb_file: Path) -> None:
    """One query could move to seconds, the other must stay in ms: keep both as they are."""
    http = "histogram_quantile(0.9, rate(http_server_duration_milliseconds_bucket[5m]))"
    live = names(
        tmp_path,
        "rpc_server_call_duration_seconds_bucket",
        "http_server_duration_milliseconds_bucket",
    )
    out, unit, _ = fix(tmp_path, kb_file, [OLD_P99, http], "--live-metrics", live, unit="ms")
    assert out == [OLD_P99, http]
    assert unit == "ms"


def test_panel_unit_follows_when_every_query_switched(tmp_path: Path, kb_file: Path) -> None:
    live = names(tmp_path, "rpc_server_call_duration_seconds_bucket")
    out, unit, _ = fix(tmp_path, kb_file, [OLD_P99], "--live-metrics", live, unit="ms")
    assert out == [NEW_P99]
    assert unit == "s"


# -- labels ---------------------------------------------------------------------------------


def test_label_not_sent_yet_keeps_the_query_and_legend(tmp_path: Path, kb_file: Path) -> None:
    expr = 'sum by (http_method) (http_server_request_duration_seconds_count{http_method="GET"})'
    live = names(tmp_path, "http_method", file="labels.json")
    out, _, text = fix(tmp_path, kb_file, [expr], "--live-labels", live)
    assert out == [expr]
    assert "still sent only under the old name" in text
    legend = json.loads((tmp_path / "dash.json").read_text())["panels"][0]["targets"][0]
    assert legend["legendFormat"] == "{{http_method}}"


def test_name_in_between_is_used_when_that_is_what_is_sent() -> None:
    """otelgrpc sends rpc.response.status_code, which semconv has since renamed again."""
    kb = make_kb()
    kb.metrics["pool.b"] = [variant("1", "gauge")]
    kb.metrics["pool.a"] = [variant("1", "gauge")]
    kb.metrics["pool.c"] = [variant("1", "gauge")]
    kb.renames += [
        rename(RenameKind.METRIC, "pool.a", ["pool.b"]),
        rename(RenameKind.METRIC, "pool.b", ["pool.c"]),
        rename(RenameKind.ATTRIBUTE, "lab.a", ["lab.b"]),
        rename(RenameKind.ATTRIBUTE, "lab.b", ["lab.c"]),
    ]
    index = KBIndex(kb)

    def run(src: str, metrics: set[str], labels: set[str]) -> tuple[str, set[Seen | None]]:
        opts = Options(live_metrics=frozenset(metrics), live_labels=frozenset(labels))
        res = analyze(src, index, opts)
        return (
            apply_edits(src, [e for f in res.findings for e in f.edits]),
            {f.seen for f in res.findings},
        )

    src = 'pool_a_ratio{lab_a="x"}'
    assert run(src, {"pool_b_ratio"}, {"lab_b"}) == ('pool_b_ratio{lab_b="x"}', {Seen.NEW})
    assert run(src, {"pool_c_ratio"}, {"lab_c"}) == ('pool_c_ratio{lab_c="x"}', {Seen.NEW})
    # already on the name in between, and nothing sends the newest one yet
    assert run('pool_b_ratio{lab_b="x"}', {"pool_b_ratio"}, {"lab_b"})[1] == {Seen.OLD}


# -- scan -----------------------------------------------------------------------------------


def test_scan_says_what_is_sent(tmp_path: Path, kb_file: Path) -> None:
    fix(tmp_path, kb_file, [OLD_POOL], "--dry-run")
    dash = str(tmp_path / "dash.json")
    base = ["scan", dash, "--json", "--kb", str(kb_file), "--live-metrics"]
    data = json.loads(runner.invoke(app, [*base, names(tmp_path, OLD_POOL)]).output)
    assert "still sent only under the old name" in data["findings"][0]["message"]
    data = json.loads(runner.invoke(app, [*base, names(tmp_path, OLD_POOL, NEW_POOL)]).output)
    assert "sent under both names" in data["findings"][0]["message"]
