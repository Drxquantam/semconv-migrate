import pytest

from semconv_migrate.kb.index import KBIndex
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

EV = Evidence(
    source=Source.REGISTRY,
    release="v1.0.0",
    file="model/x.yaml",
    line=1,
    url="https://example.invalid/x#L1",
    text="Unit: ms -> s",
)


def variant(unit: str, instrument: str, rel: str = "v1.0.0") -> MetricVariant:
    return MetricVariant(
        unit=unit, instrument=instrument, first_release=rel, last_release=rel, evidence=EV
    )


def rename(
    kind: RenameKind, old: str, new: list[str], verdict: Verdict = Verdict.RENAMED, **kw: object
) -> Rename:
    data = {"id": f"{kind.value}:{old}", "kind": kind, "old": old, "new": new}
    return Rename.model_validate({**data, "verdict": verdict, "evidence": [EV], **kw})


def make_kb() -> KnowledgeBase:
    attrs = [
        "http.method",
        "http.request.method",
        "http.status_code",
        "http.response.status_code",
        "net.peer.name",
        "server.address",
        "client.address",
        "http.target",
        "url.path",
        "url.query",
        "net.sock.family",
        "rpc.system",
        "rpc.system.name",
        "pool.name",
        "db.client.connection.pool.name",
        "service.name",
    ]
    return KnowledgeBase(
        semconv_repository="x",
        releases=["v1.0.0"],
        latest_release="v1.0.0",
        latest_commit="x",
        metrics={
            "http.server.duration": [variant("ms", "histogram", "pre"), variant("s", "histogram")],
            "http.server.request.duration": [variant("s", "histogram")],
            "db.client.connections.usage": [variant("{connection}", "updowncounter")],
            "db.client.connection.count": [variant("{connection}", "updowncounter")],
            "rpc.server.duration": [variant("ms", "histogram")],
            "rpc.server.call.duration": [variant("s", "histogram")],
            "process.cpu.time": [variant("s", "counter")],
            "old.gone": [variant("By", "gauge")],
            "jvm.mem.used": [variant("By", "gauge")],
            "jvm.mem.used.kb": [variant("kBy", "gauge")],
        },
        attributes={a: AttributeInfo(first_release="v1.0.0", last_release="v1.0.0") for a in attrs},
        renames=[
            rename(RenameKind.METRIC, "http.server.duration", ["http.server.request.duration"]),
            rename(
                RenameKind.METRIC, "db.client.connections.usage", ["db.client.connection.count"]
            ),
            rename(RenameKind.METRIC, "rpc.server.duration", ["rpc.server.call.duration"]),
            rename(RenameKind.METRIC, "old.gone", [], Verdict.REMOVED),
            rename(RenameKind.METRIC, "jvm.mem.used.kb", ["jvm.mem.used"]),
            rename(RenameKind.ATTRIBUTE, "http.method", ["http.request.method"]),
            rename(RenameKind.ATTRIBUTE, "http.status_code", ["http.response.status_code"]),
            rename(
                RenameKind.ATTRIBUTE,
                "net.peer.name",
                ["server.address", "client.address"],
                Verdict.CONDITIONAL,
            ),
            rename(RenameKind.ATTRIBUTE, "http.target", ["url.path", "url.query"], Verdict.SPLIT),
            rename(RenameKind.ATTRIBUTE, "net.sock.family", [], Verdict.REMOVED),
            rename(RenameKind.ATTRIBUTE, "rpc.system", ["rpc.system.name"]),
            Rename(
                id="attribute:pool.name@db",
                kind=RenameKind.ATTRIBUTE,
                old="pool.name",
                new=["db.client.connection.pool.name"],
                verdict=Verdict.RENAMED,
                scope_metrics=["db.client.connection.count", "db.client.connections.usage"],
                evidence=[EV],
            ),
            Rename(
                id="attribute_value:rpc.system.name=apache_dubbo",
                kind=RenameKind.ATTRIBUTE_VALUE,
                old="apache_dubbo",
                new=["dubbo"],
                verdict=Verdict.RENAMED,
                attribute="rpc.system.name",
                evidence=[EV],
            ),
        ],
    )


@pytest.fixture(scope="session")
def index() -> KBIndex:
    return KBIndex(make_kb())
