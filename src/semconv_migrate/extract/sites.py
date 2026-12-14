"""Find every PromQL expression (and label templates tied to it) in dashboard and rule files."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ruamel.yaml.error import YAMLError
from ruamel.yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from semconv_migrate.extract.textmap import (
    DecodeError,
    Layer,
    Path,
    compose_yaml,
    decode_yaml_scalar,
    scalar_value,
    scan_json,
    to_parent,
)


class SiteKind(StrEnum):
    PROMQL = "promql"
    VARIABLE_QUERY = "variable_query"  # Grafana template variable query (label_values etc.)
    LEGEND = "legend"  # Grafana legendFormat, e.g. {{http_method}}
    RULE_TEMPLATE = "rule_template"  # alert labels/annotations, e.g. {{ $labels.http_method }}
    PANEL_UNIT = "panel_unit"  # Grafana panel display unit, e.g. "ms"


@dataclass
class StrSpan:
    value: str
    layer: Layer | None  # None when exact offsets could not be established (read-only)


@dataclass
class Site:
    file: str
    location: str
    kind: SiteKind
    expr: str
    layers: list[Layer] | None
    container: str
    title: str | None = None
    group: int = 0
    linked: list[Site] = field(default_factory=list)
    sources: list[Site] = field(default_factory=list)  # queries whose values a PANEL_UNIT shows

    @property
    def writable(self) -> bool:
        return self.layers is not None

    def raw_offset(self, i: int) -> int | None:
        return None if self.layers is None else to_parent(self.layers, i)


@dataclass
class Doc:
    value: Any
    strings: dict[Path, StrSpan]


def json_doc(text: str) -> Doc:
    value, strings = scan_json(text)
    return Doc(value, {p: StrSpan(v, layer) for p, (v, layer, _) in strings.items()})


def _yaml_value(text: str, node: Node, path: Path, strings: dict[Path, StrSpan]) -> Any:
    if isinstance(node, ScalarNode):
        if (
            str(node.tag).endswith(":str")
            or node.style is not None
            or node.tag == "tag:yaml.org,2002:str"
        ):
            try:
                value, layer = decode_yaml_scalar(text, node)
                strings[path] = StrSpan(value, layer)
            except (DecodeError, ValueError, IndexError):
                strings[path] = StrSpan(scalar_value(node), None)
            return scalar_value(node)
        return scalar_value(node)
    if isinstance(node, SequenceNode):
        return [_yaml_value(text, n, (*path, i), strings) for i, n in enumerate(node.value)]
    if isinstance(node, MappingNode):
        out: dict[Any, Any] = {}
        for k, v in node.value:
            key = k.value if isinstance(k, ScalarNode) else str(k)
            out[key] = _yaml_value(text, v, (*path, key), strings)
        return out
    return None


def yaml_docs(text: str) -> list[Doc]:
    docs: list[Doc] = []
    for node in compose_yaml(text):
        strings: dict[Path, StrSpan] = {}
        value = _yaml_value(text, node, (), strings)
        docs.append(Doc(value, strings))
    return docs


def render_path(path: Path) -> str:
    out = ""
    for p in path:
        if isinstance(p, int):
            out += f"[{p}]"
        elif re.fullmatch(r"[A-Za-z_][\w-]*", p):
            out += f".{p}" if out else p
        else:
            out += f"[{json.dumps(p)}]"
    return out


_NON_PROM = (
    "loki",
    "elasticsearch",
    "influx",
    "graphite",
    "tempo",
    "jaeger",
    "zipkin",
    "cloudwatch",
    "mysql",
    "postgres",
    "mssql",
    "opensearch",
    "splunk",
    "datadog",
    "testdata",
    "grafana-pyroscope",
    "parca",
    "stackdriver",
    "azure",
    "x-ray",
    "tempo",
    "clickhouse",
    "__expr__",
    "expression",
)


def is_non_prometheus(ds: Any) -> bool:
    """True when a Grafana datasource reference is clearly not Prometheus-compatible."""
    if isinstance(ds, dict):
        t = str(ds.get("type", "")).lower()
        return any(x in t for x in _NON_PROM)
    if isinstance(ds, str):
        low = ds.lower()
        return any(x in low for x in _NON_PROM)
    return False


class _Collector:
    def __init__(self, file: str) -> None:
        self.file = file
        self.sites: list[Site] = []
        self._group = 0

    def next_group(self) -> int:
        self._group += 1
        return self._group

    def add(
        self,
        doc: Doc,
        path: Path,
        kind: SiteKind,
        container: str,
        prefix: str,
        layers: list[Layer] | None,
        title: str | None,
        group: int,
    ) -> Site | None:
        span = doc.strings.get(path)
        if span is None or not span.value.strip():
            return None
        site_layers = None
        if layers is not None and span.layer is not None:
            site_layers = [*layers, span.layer]
        site = Site(
            self.file,
            prefix + render_path(path),
            kind,
            span.value,
            site_layers,
            container,
            title,
            group,
        )
        self.sites.append(site)
        return site

    # -- Grafana dashboards --------------------------------------------------------------
    def grafana(self, doc: Doc, root: Path, prefix: str, layers: list[Layer] | None) -> None:
        dash = _get(doc.value, root)
        if not isinstance(dash, dict):
            return
        self._panels(doc, root, dash, prefix, layers, None)
        for i, var in enumerate(_get(dash, ("templating", "list")) or []):
            if not isinstance(var, dict) or var.get("type") != "query":
                continue
            if is_non_prometheus(var.get("datasource")):
                continue
            base = (*root, "templating", "list", i)
            group = self.next_group()
            q = var.get("query")
            qpath = (*base, "query", "query") if isinstance(q, dict) else (*base, "query")
            self.add(
                doc,
                qpath,
                SiteKind.VARIABLE_QUERY,
                "grafana-dashboard",
                prefix,
                layers,
                f"variable {var.get('name', '')}",
                group,
            )
            self.add(
                doc,
                (*base, "definition"),
                SiteKind.VARIABLE_QUERY,
                "grafana-dashboard",
                prefix,
                layers,
                f"variable {var.get('name', '')}",
                group,
            )
        for i, ann in enumerate(_get(dash, ("annotations", "list")) or []):
            if isinstance(ann, dict) and isinstance(ann.get("expr"), str):
                if is_non_prometheus(ann.get("datasource")):
                    continue
                self.add(
                    doc,
                    (*root, "annotations", "list", i, "expr"),
                    SiteKind.PROMQL,
                    "grafana-dashboard",
                    prefix,
                    layers,
                    f"annotation {ann.get('name', '')}",
                    self.next_group(),
                )

    def _panels(
        self,
        doc: Doc,
        root: Path,
        container: Any,
        prefix: str,
        layers: list[Layer] | None,
        parent_ds: Any,
    ) -> None:
        for key in ("panels", "rows"):
            for i, panel in enumerate(container.get(key) or []):
                if not isinstance(panel, dict):
                    continue
                ppath = (*root, key, i)
                ds = panel.get("datasource", parent_ds)
                title = panel.get("title")
                queries: list[Site] = []
                for j, target in enumerate(panel.get("targets") or []):
                    if not isinstance(target, dict) or not isinstance(target.get("expr"), str):
                        continue
                    if is_non_prometheus(target.get("datasource", ds)):
                        continue
                    group = self.next_group()
                    site = self.add(
                        doc,
                        (*ppath, "targets", j, "expr"),
                        SiteKind.PROMQL,
                        "grafana-dashboard",
                        prefix,
                        layers,
                        title,
                        group,
                    )
                    legend = self.add(
                        doc,
                        (*ppath, "targets", j, "legendFormat"),
                        SiteKind.LEGEND,
                        "grafana-dashboard",
                        prefix,
                        layers,
                        title,
                        group,
                    )
                    if site is not None:
                        queries.append(site)
                    if site is not None and legend is not None:
                        site.linked.append(legend)
                        self.sites.remove(legend)
                if queries and isinstance(_get(panel, ("fieldConfig", "defaults", "unit")), str):
                    unit = self.add(
                        doc,
                        (*ppath, "fieldConfig", "defaults", "unit"),
                        SiteKind.PANEL_UNIT,
                        "grafana-dashboard",
                        prefix,
                        layers,
                        title,
                        self.next_group(),
                    )
                    if unit is not None:
                        unit.sources = queries
                self._panels(doc, ppath, panel, prefix, layers, ds)
                model = (
                    panel.get("libraryPanel", {}).get("model")
                    if isinstance(panel.get("libraryPanel"), dict)
                    else None
                )
                if isinstance(model, dict):
                    self._panels(
                        doc, (*ppath, "libraryPanel"), {"panels": [model]}, prefix, layers, ds
                    )

    # -- rules (Prometheus, PrometheusRule CRD, Grafana alerting) ---------------------------
    def generic(
        self, doc: Doc, value: Any, path: Path, prefix: str, layers: list[Layer] | None
    ) -> None:
        if isinstance(value, dict):
            if isinstance(value.get("expr"), str) and ("alert" in value or "record" in value):
                group = self.next_group()
                name = value.get("alert") or value.get("record")
                site = self.add(
                    doc,
                    (*path, "expr"),
                    SiteKind.PROMQL,
                    "prometheus-rules",
                    prefix,
                    layers,
                    str(name),
                    group,
                )
                for sect in ("labels", "annotations"):
                    for k, v in (value.get(sect) or {}).items():
                        if isinstance(v, str) and "{{" in v:
                            t = self.add(
                                doc,
                                (*path, sect, k),
                                SiteKind.RULE_TEMPLATE,
                                "prometheus-rules",
                                prefix,
                                layers,
                                str(name),
                                group,
                            )
                            if site is not None and t is not None:
                                site.linked.append(t)
                                self.sites.remove(t)
                return
            model = value.get("model")
            if (
                isinstance(model, dict)
                and isinstance(model.get("expr"), str)
                and ("refId" in value or "datasourceUid" in value)
            ):
                if not is_non_prometheus(model.get("datasource")) and value.get(
                    "datasourceUid"
                ) not in ("__expr__", "-100"):
                    self.add(
                        doc,
                        (*path, "model", "expr"),
                        SiteKind.PROMQL,
                        "grafana-alerting",
                        prefix,
                        layers,
                        value.get("refId"),
                        self.next_group(),
                    )
                return
            if _looks_like_dashboard(value):
                self.grafana(doc, path, prefix, layers)
                return
            if "dashboard" in value and _looks_like_dashboard(value.get("dashboard")):
                self.grafana(doc, (*path, "dashboard"), prefix, layers)
                return
            for k, v in value.items():
                self.generic(doc, v, (*path, k), prefix, layers)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                self.generic(doc, v, (*path, i), prefix, layers)
        elif isinstance(value, str) and len(value) > 20:
            self._embedded(doc, value, path, prefix, layers)

    def _embedded(
        self, doc: Doc, value: str, path: Path, prefix: str, layers: list[Layer] | None
    ) -> None:
        stripped = value.lstrip()
        span = doc.strings.get(path)
        inner_layers = None
        if layers is not None and span is not None and span.layer is not None:
            inner_layers = [*layers, span.layer]
        inner_prefix = f"{prefix}{render_path(path)} > "
        if stripped.startswith("{") and ('"panels"' in value or '"rows"' in value):
            try:
                inner = json_doc(value)
            except (DecodeError, ValueError, IndexError):
                return
            self.generic(inner, inner.value, (), inner_prefix, inner_layers)
        elif "expr" in value and ("groups" in value or "rules" in value) and "\n" in value:
            try:
                docs = yaml_docs(value)
            except (YAMLError, ValueError):
                return
            for k, d in enumerate(docs):
                p = inner_prefix if len(docs) == 1 else f"{inner_prefix}[doc {k}] "
                self.generic(d, d.value, (), p, inner_layers)


def _looks_like_dashboard(v: Any) -> bool:
    return (
        isinstance(v, dict)
        and (isinstance(v.get("panels"), list) or isinstance(v.get("rows"), list))
        and ("title" in v or "templating" in v or "schemaVersion" in v or "uid" in v)
    )


def _get(value: Any, path: Path) -> Any:
    for p in path:
        if isinstance(value, dict) and isinstance(p, str):
            value = value.get(p)
        elif isinstance(value, list) and isinstance(p, int) and p < len(value):
            value = value[p]
        else:
            return None
    return value


_MAY_HOLD_QUERIES = re.compile(r"""\bexpr\\?["']?\s*:|label_values\s*\(|query_result\s*\(""")


def extract(file: str, text: str) -> list[Site]:
    """All query sites in one file's text. Raises ValueError for unparseable files."""
    if not _MAY_HOLD_QUERIES.search(text):
        return []
    c = _Collector(file)
    if file.lower().endswith(".json"):
        doc = json_doc(text)
        c.generic(doc, doc.value, (), "", [])
    else:
        docs = yaml_docs(text)
        for k, d in enumerate(docs):
            prefix = "" if len(docs) == 1 else f"[doc {k}] "
            c.generic(d, d.value, (), prefix, [])
    return c.sites
