import shutil
import subprocess
from pathlib import Path

import pytest

from semconv_migrate.kb.build import (
    BuildConfig,
    build,
    classify_deprecation,
    classify_text,
    normalize_remote,
    parse_guide,
    scan_registry,
    source_namespace,
)
from semconv_migrate.kb.models import Verdict


@pytest.mark.parametrize(
    ("text", "verdict", "targets"),
    [
        ("Replaced by `http.request.method`.", Verdict.RENAMED, ["http.request.method"]),
        ("Replaced by `cpu.mode`", Verdict.RENAMED, ["cpu.mode"]),
        ("Deprecated, use `url.full` instead.", Verdict.RENAMED, ["url.full"]),
        ("Use `server.address` instead.", Verdict.RENAMED, ["server.address"]),
        ("Split to `url.path` and `url.query.", Verdict.UNCLEAR, []),
        ("Split to `network.transport` and `network.type`.", Verdict.SPLIT,
         ["network.transport", "network.type"]),
        ("Replaced by `server.address` on client spans and `client.address` on server spans.",
         Verdict.CONDITIONAL, ["server.address", "client.address"]),
        ("No replacement at this time.", Verdict.REMOVED, []),
        ("Replaced by `db.client.connection.state` and something else.", Verdict.UNCLEAR,
         ["db.client.connection.state"]),
        ("Deprecated, no longer used.", Verdict.UNCLEAR, []),
        ("Replaced by `rpc.server.call.duration` with unit `s`.", Verdict.RENAMED,
         ["rpc.server.call.duration"]),
        ("Replaced by `gen_ai.x`, which has moved to the [GenAI repo](https://x).",
         Verdict.RENAMED, ["gen_ai.x"]),
        ("Moved to the [OpenTelemetry GenAI semantic conventions repository](https://x).",
         Verdict.MOVED, []),
        ("Use `server.address` on the client side or `client.address` on the server side.",
         Verdict.CONDITIONAL, ["server.address", "client.address"]),
        ("Replaced by `a.b` and `c.d`.", Verdict.SPLIT, ["a.b", "c.d"]),
        ("Replaced by `a.b` (string).", Verdict.RENAMED, ["a.b"]),
    ],
)  # fmt: skip
def test_classify_text(text: str, verdict: Verdict, targets: list[str]) -> None:
    d = classify_text(text)
    assert d.verdict == verdict
    assert d.targets == targets


def test_structured_deprecation() -> None:
    d = classify_deprecation({"reason": "renamed", "renamed_to": "http.request.method"}, "")
    assert (d.verdict, d.targets) == (Verdict.RENAMED, ["http.request.method"])
    assert classify_deprecation({"reason": "obsoleted"}, "").verdict == Verdict.REMOVED
    d = classify_deprecation(
        {"reason": "obsoleted", "note": "Split to `url.path` and `url.query`."}, ""
    )
    assert (d.verdict, d.targets) == (Verdict.SPLIT, ["url.path", "url.query"])
    d = classify_deprecation({"reason": "uncategorized", "note": "Replaced by `a.b`."}, "")
    assert (d.verdict, d.targets) == (Verdict.RENAMED, ["a.b"])


def test_brief_used_when_only_stability_marks_deprecation() -> None:
    d = classify_deprecation(None, "Deprecated, use `http.request.method` instead.")
    assert d.targets == ["http.request.method"]


def test_scan_registry_old_prefix_style() -> None:
    yaml_text = """groups:
  - id: attributes.http.deprecated
    type: attribute_group
    prefix: http
    attributes:
      - id: method
        type: string
        brief: 'Deprecated, use `http.request.method` instead.'
        stability: deprecated
  - id: metric.http.server.duration
    type: metric
    metric_name: http.server.duration
    instrument: histogram
    unit: "s"
"""
    rel = scan_registry("v1.21.0", {"model/deprecated/http.yaml": yaml_text})
    d = rel.attributes["http.method"]
    assert d.line == 6
    assert d.deprecation is not None
    assert d.deprecation.targets == ["http.request.method"]
    m = rel.metrics["http.server.duration"]
    assert (m.unit, m.instrument, m.line) == ("s", "histogram", 10)


def test_scan_registry_structured_style() -> None:
    yaml_text = """groups:
  - id: registry.http.deprecated
    type: attribute_group
    attributes:
      - id: http.method
        type: string
        deprecated:
          reason: renamed
          renamed_to: http.request.method
"""
    rel = scan_registry("v1.45.0", {"model/http/deprecated/registry-deprecated.yaml": yaml_text})
    dep = rel.attributes["http.method"].deprecation
    assert dep is not None
    assert dep.verdict == Verdict.RENAMED


GUIDE = """# Guide

### HTTP server duration metric

Metric changes:

- **Name**: `http.server.duration` &rarr; `http.server.request.duration`
- **Unit**: `ms` &rarr; `s`

| Attribute change | Comments |
| --- | --- |
| `http.route` | No change |
| `http.method` → `http.request.method` | |
| New: `error.type` | |

### K8s Deployment metrics

| Old (Collector) | New |
| --- | --- |
| `k8s.deployment.desired` (type: `gauge`) | `k8s.deployment.pod.desired` (type: `updowncounter`) |
| `k8s.resource_quota.{name,uid}` | `k8s.resourcequota.{name,uid}` |

### `rpc.system.name` values

| Change | PR |
| --- | --- |
| `apache_dubbo` &rarr; `dubbo` | #1 |
"""


def test_parse_guide_sections() -> None:
    sections, skipped = parse_guide("docs/x-migration.md", GUIDE)
    by_heading = {s.heading: s for s in sections}
    http = by_heading["HTTP server duration metric"]
    assert [(r.old, r.new, r.line) for r in http.name_rows] == [
        (["http.server.duration"], ["http.server.request.duration"], 7)
    ]
    assert http.unit == ("ms", "s", 8)
    assert [(r.old, r.new) for r in http.table_rows] == [(["http.method"], ["http.request.method"])]
    k8s = by_heading["K8s Deployment metrics"]
    row = k8s.table_rows[0]
    assert (row.old, row.new, row.old_type, row.new_type) == (
        ["k8s.deployment.desired"],
        ["k8s.deployment.pod.desired"],
        "gauge",
        "updowncounter",
    )
    assert [(r.old, r.new) for r in k8s.table_rows[1:]] == [
        (["k8s.resource_quota.name"], ["k8s.resourcequota.name"]),
        (["k8s.resource_quota.uid"], ["k8s.resourcequota.uid"]),
    ]
    assert skipped == []
    values = by_heading["`rpc.system.name` values"]
    assert [(r.old, r.new) for r in values.table_rows] == [(["apache_dubbo"], ["dubbo"])]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo, check=True, capture_output=True,
    )  # fmt: skip


METRIC = """\
groups:
  - id: metric.{name}
    type: metric
    metric_name: {name}
    brief: x
    instrument: gauge
    unit: "1"
    stability: development
{extra}"""


def _release(repo: Path, tag: str, metrics: dict[str, str]) -> None:
    model = repo / "model"
    if model.exists():
        shutil.rmtree(model)
    model.mkdir()
    for i, (name, extra) in enumerate(metrics.items()):
        (model / f"m{i}.yaml").write_text(METRIC.format(name=name, extra=extra), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", tag)
    _git(repo, "tag", tag)


def test_build_ignores_renames_reverted_in_latest_release(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git not available")
    repo = tmp_path / "semconv"
    repo.mkdir()
    _git(repo, "init", "-q")
    dep = "    deprecated:\n      reason: renamed\n      renamed_to: {to}\n"
    _release(repo, "v1.21.0", {"a.util": "", "b.util": dep.format(to="a.util")})
    _release(repo, "v1.22.0", {"a.util": dep.format(to="b.util"), "b.util": ""})
    kb, _ = build(repo)
    assert [(r.old, r.new) for r in kb.renames] == [("a.util", ["b.util"])]
    assert kb.renames[0].evidence[0].release == "v1.22.0"


@pytest.mark.parametrize(
    ("file", "ns"),
    [
        ("model/db/deprecated/registry-deprecated.yaml", "db"),
        ("docs/non-normative/k8s-migration.md", "k8s"),
        ("docs/non-normative/http-migration.md", "http"),
        ("README.md", None),
    ],
)
def test_source_namespace(file: str, ns: str | None) -> None:
    assert source_namespace(file) == ns


ATTR = """\
groups:
  - id: registry.db.deprecated
    type: attribute_group
    brief: x
    attributes:
      - id: state
        type: string
        brief: x
        stability: development
{extra}"""


def test_build_scopes_generic_attribute_names_to_their_namespace(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git not available")
    repo = tmp_path / "semconv"
    repo.mkdir()
    _git(repo, "init", "-q")
    for tag, extra in (
        ("v1.21.0", ""),
        ("v1.22.0", "        deprecated:\n          reason: renamed\n"
                    "          renamed_to: db.client.connection.state\n"),
    ):  # fmt: skip
        model = repo / "model"
        if model.exists():
            shutil.rmtree(model)
        (model / "db").mkdir(parents=True)
        (model / "system").mkdir()
        attr = ATTR.format(extra=extra)
        (model / "db" / "registry.yaml").write_text(attr, encoding="utf-8")
        (model / "db" / "metrics.yaml").write_text(
            METRIC.format(name="db.client.connection.count", extra=""), encoding="utf-8"
        )
        (model / "system" / "metrics.yaml").write_text(
            METRIC.format(name="system.cpu.time", extra=""), encoding="utf-8"
        )
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", tag)
        _git(repo, "tag", tag)
    kb, _ = build(repo)
    (state,) = [r for r in kb.renames if r.old == "state"]
    assert state.scope_metrics == ["db.client.connection.count"]
    assert state.id == "attribute:state@db"


ACME = """\
groups:
  - id: metric.acme.checkout.duration
    type: metric
    metric_name: acme.checkout.duration
    brief: x
    instrument: histogram
    unit: s
    stability: development
{extra}  - id: metric.acme.checkout.request.duration
    type: metric
    metric_name: acme.checkout.request.duration
    brief: x
    instrument: histogram
    unit: s
    stability: development
"""
ACME_DEP = (
    "    deprecated:\n      reason: renamed\n      renamed_to: acme.checkout.request.duration\n"
)


def _acme_release(repo: Path, tag: str | None, extra: str) -> None:
    model = repo / "semconv"
    model.mkdir(exist_ok=True)
    (model / "checkout.yaml").write_text(ACME.format(extra=extra), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", tag or "change")
    if tag:
        _git(repo, "tag", tag)


@pytest.fixture
def acme_repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git not available")
    repo = tmp_path / "acme-conventions"
    repo.mkdir()
    _git(repo, "init", "-q")
    return repo


def test_build_custom_registry_with_own_tags_and_layout(acme_repo: Path) -> None:
    _acme_release(acme_repo, "conventions-0.9.0", "")
    _acme_release(acme_repo, "conventions-1.0.0", ACME_DEP)
    _git(acme_repo, "tag", "unrelated")
    config = BuildConfig(
        model_dir="semconv", tag_glob="conventions-*", since=None,
        repo_url="https://git.example.com/acme/conventions", name="acme",
    )  # fmt: skip
    kb, report = build(acme_repo, config)
    assert report.releases == ["conventions-0.9.0", "conventions-1.0.0"]
    assert kb.name == "acme"
    assert kb.latest_release == "conventions-1.0.0"
    (r,) = kb.renames
    assert (r.old, r.new, r.deprecated_in) == (
        "acme.checkout.duration", ["acme.checkout.request.duration"], "conventions-1.0.0",
    )  # fmt: skip
    ev = r.evidence[0]
    assert ev.file == "semconv/checkout.yaml"
    assert ev.url == (
        f"https://git.example.com/acme/conventions/blob/conventions-1.0.0/semconv/checkout.yaml#L{ev.line}"
    )


def test_build_custom_registry_without_tags_uses_head(acme_repo: Path) -> None:
    _acme_release(acme_repo, None, ACME_DEP)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=acme_repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    kb, report = build(acme_repo, BuildConfig(model_dir="semconv", since=None, repo_url=None))
    assert report.releases == [head[:12]]
    assert kb.latest_commit == head
    assert [r.old for r in kb.renames] == ["acme.checkout.duration"]
    assert kb.renames[0].evidence[0].url == ""


def test_build_upstream_still_requires_release_tags(acme_repo: Path) -> None:
    _acme_release(acme_repo, None, ACME_DEP)
    with pytest.raises(ValueError, match="no release tags"):
        build(acme_repo)


@pytest.mark.parametrize(
    ("remote", "url"),
    [
        ("git@github.com:acme/conventions.git", "https://github.com/acme/conventions"),
        ("https://github.com/acme/conventions.git", "https://github.com/acme/conventions"),
        (
            "https://user:secret@gitlab.example.com/acme/conv",
            "https://gitlab.example.com/acme/conv",
        ),
        ("ssh://git@git.example.com:2222/acme/conv.git", "https://git.example.com/acme/conv"),
        ("/srv/git/conv", None),
        ("", None),
    ],
)
def test_normalize_remote(remote: str, url: str | None) -> None:
    assert normalize_remote(remote) == url
