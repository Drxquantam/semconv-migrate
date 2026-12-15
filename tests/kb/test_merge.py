from semconv_migrate.kb.index import KBIndex, merge
from semconv_migrate.kb.models import (
    Evidence,
    KnowledgeBase,
    MetricVariant,
    Rename,
    RenameKind,
    Source,
    Verdict,
)
from tests.engine.conftest import make_kb


def _variant(unit: str) -> MetricVariant:
    ev = Evidence(source=Source.REGISTRY, release="2.0.0", file="m.yaml", line=1, url="")
    return MetricVariant(
        unit=unit, instrument="histogram", first_release="2.0.0", last_release="2.0.0", evidence=ev
    )


def acme_kb() -> KnowledgeBase:
    return KnowledgeBase(
        name="acme",
        semconv_repository="https://git.example.com/acme/conventions",
        releases=["2.0.0"],
        latest_release="2.0.0",
        latest_commit="abc",
        metrics={
            "acme.checkout.duration": [_variant("s")],
            "acme.checkout.request.duration": [_variant("s")],
        },
        attributes={},
        renames=[
            Rename(
                id="metric:acme.checkout.duration",
                kind=RenameKind.METRIC,
                old="acme.checkout.duration",
                new=["acme.checkout.request.duration"],
                verdict=Verdict.RENAMED,
                old_unit="s",
                new_unit="s",
                old_instrument="histogram",
                new_instrument="histogram",
            ),
            Rename(
                id="metric:rpc.server.duration",
                kind=RenameKind.METRIC,
                old="rpc.server.duration",
                new=["acme.rpc.duration"],
                verdict=Verdict.RENAMED,
            ),
        ],
    )


def test_merge_keeps_base_and_adds_extra() -> None:
    base = make_kb()
    merged = merge(base, [acme_kb()])
    ids = {r.id for r in merged.renames}
    assert "metric:acme.checkout.duration" in ids
    assert {r.id for r in base.renames} <= ids
    assert "acme.checkout.duration" in merged.metrics
    assert "http.server.duration" in merged.metrics
    assert merged.latest_release == base.latest_release


def test_merge_extra_wins_on_the_same_rename() -> None:
    merged = merge(make_kb(), [acme_kb()])
    (r,) = [r for r in merged.renames if r.id == "metric:rpc.server.duration"]
    assert r.new == ["acme.rpc.duration"]


def test_index_label_names_every_source() -> None:
    assert KBIndex(make_kb()).label == "v1.0.0"
    index = KBIndex(make_kb(), [acme_kb()])
    assert index.label == "v1.0.0 + acme 2.0.0"
    assert index.metric_renames["acme.checkout.duration"].new == ["acme.checkout.request.duration"]
    assert "acme_checkout_duration_seconds_bucket" in index.series
