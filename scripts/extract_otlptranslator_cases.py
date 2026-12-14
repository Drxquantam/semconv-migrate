"""Extract table-driven test cases from a prometheus/otlptranslator checkout into JSON.

Usage: python scripts/extract_otlptranslator_cases.py PATH_TO_CHECKOUT OUT_JSON
"""

import json
import re
import subprocess
import sys
from pathlib import Path

STRATEGIES = {
    "UnderscoreEscapingWithSuffixes": (True, False),
    "UnderscoreEscapingWithoutSuffixes": (False, False),
    "NoUTF8EscapingWithSuffixes": (True, True),
    "NoTranslation": (False, True),
}
TYPES = {
    "MetricTypeUnknown": "unknown",
    "MetricTypeNonMonotonicCounter": "non_monotonic_counter",
    "MetricTypeMonotonicCounter": "monotonic_counter",
    "MetricTypeGauge": "gauge",
    "MetricTypeHistogram": "histogram",
    "MetricTypeExponentialHistogram": "exponential_histogram",
    "MetricTypeSummary": "summary",
}


def split_cases(body: str) -> list[str]:
    """Split the body of a `tests := []struct{...}{ ... }` literal into case blocks."""
    cases, depth, start = [], 0, None
    i = 0
    while i < len(body):
        c = body[i]
        if c == '"':
            j = i + 1
            while body[j] != '"':
                j += 2 if body[j] == "\\" else 1
            i = j + 1
            continue
        if c == "`":
            i = body.index("`", i + 1) + 1
            continue
        if c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0 and start is not None:
                cases.append(body[start : i + 1])
        i += 1
    return cases


def go_str(expr: str) -> str:
    expr = expr.strip()
    if expr.startswith("`"):
        return expr[1:-1]
    m = re.fullmatch(r'strings\.Repeat\("(.*)", (\d+)\)', expr)
    if m:
        return m.group(1) * int(m.group(2))
    return json.loads(expr)


def field(block: str, name: str) -> str | None:
    m = re.search(
        rf"\b{name}:\s*(\"(?:\\.|[^\"\\])*\"|`[^`]*`|strings\.Repeat\([^)]*\)|[\w.]+)", block
    )
    return m.group(1) if m else None


def table_body(src: str, func: str) -> str:
    start = src.index(f"func {func}(")
    lit = src.index("}{", src.index("tests := []struct", start)) + 2
    depth, i = 1, lit
    while depth:
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        i += 1
    return src[lit : i - 1]


def metric_cases(src: str) -> list[dict[str, object]]:
    out = []
    for block in split_cases(table_body(src, "TestMetricNamer_Build")):
        namer_m = re.search(
            r"namer:\s*(NewMetricNamer\(([^)]*)\)|MetricNamer\{(.*?)\n\t\t\t\})", block, re.S
        )
        assert namer_m, block
        if namer_m.group(2) is not None:
            ns_expr, strat = (x.strip() for x in namer_m.group(2).rsplit(",", 1))
            suffixes, utf8 = STRATEGIES[strat]
            namer = {
                "namespace": go_str(ns_expr),
                "with_suffixes": suffixes,
                "utf8_allowed": utf8,
                "legacy_unit_mapping": False,
            }
        else:
            nb = namer_m.group(3)
            namer = {
                "namespace": go_str(field(nb, "Namespace") or '""'),
                "with_suffixes": field(nb, "WithMetricSuffixes") == "true",
                "utf8_allowed": field(nb, "UTF8Allowed") == "true",
                "legacy_unit_mapping": field(nb, "LegacyUnitMapping") == "true",
            }
        metric_m = re.search(r"metric:\s*Metric\{(.*?)\n\t\t\t\}", block, re.S)
        assert metric_m, block
        mb = metric_m.group(1)
        out.append(
            {
                "name": go_str(field(block, "name") or '""'),
                "namer": namer,
                "metric": {
                    "name": go_str(field(mb, "Name") or '""'),
                    "unit": go_str(field(mb, "Unit") or '""'),
                    "type": TYPES[(field(mb, "Type") or "MetricTypeUnknown")],
                },
                "want": go_str(field(block, "wantMetricName") or '""'),
                "want_unit": go_str(field(block, "wantUnitName") or '""'),
                "want_error": bool(field(block, "wantError")),
            }
        )
    return out


def label_cases(src: str) -> list[dict[str, object]]:
    """Expand the shared labelTestCases table into the configurations TestBuildLabel* use."""
    start = src.index("var labelTestCases")
    lit = src.index("}{", start) + 2
    depth, i = 1, lit
    while depth:
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        i += 1
    out: list[dict[str, object]] = []

    def get(block: str, name: str) -> str:
        v = field(block, name)
        return go_str(v) if v and not v.startswith("errors") else ""

    def has(block: str, name: str) -> bool:
        return re.search(rf"\b{name}:", block) is not None

    def case(label: str, utf8: bool, us: bool, pm: bool, want: str, err: bool) -> None:
        out.append(
            {
                "label": label,
                "utf8_allowed": utf8,
                "underscore_sanitization": us,
                "preserve_multiple_underscores": pm,
                "want": want,
                "want_error": err,
            }
        )

    for b in split_cases(src[lit : i - 1]):
        label = get(b, "label")
        san, smu = get(b, "sanitized"), get(b, "sanitizedMultipleUnderscores")
        sus = get(b, "sanitizedUnderscoreLabelSanitization")
        smu_us = get(b, "sanitizedMultipleUnderscoresAndUnderscoreLabelSanitization")
        err, err_mu = (
            has(b, "wantSanitizationError"),
            has(b, "wantSanitizationMultipleUnderscoresError"),
        )
        case(label, True, False, False, label, has(b, "wantUTF8Error"))
        case(label, False, False, False, san, err)
        if not err:
            case(label, False, True, False, sus or san, False)
        mu_err = err_mu or err
        case(label, False, False, True, smu or san, mu_err)
        if not mu_err:
            case(label, False, True, True, smu_us or sus or smu or san, False)
    return out


def main() -> None:
    root, out_path = Path(sys.argv[1]), Path(sys.argv[2])
    commit = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    metric_src = (root / "metric_namer_test.go").read_text(encoding="utf-8")
    label_src = (root / "label_namer_test.go").read_text(encoding="utf-8")
    data = {
        "_provenance": {
            "source": "https://github.com/prometheus/otlptranslator",
            "commit": commit,
            "files": ["metric_namer_test.go", "label_namer_test.go"],
            "license": "Apache-2.0, Copyright The Prometheus Authors",
        },
        "metric": metric_cases(metric_src),
        "label": label_cases(label_src),
    }
    out_path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(data['metric'])} metric cases, {len(data['label'])} label cases")


if __name__ == "__main__":
    main()
