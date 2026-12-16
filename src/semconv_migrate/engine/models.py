"""Findings produced by the decision engine."""

from __future__ import annotations

import hashlib
from enum import StrEnum

from pydantic import BaseModel, Field

from semconv_migrate.kb.models import Evidence


class Confidence(StrEnum):
    SAFE = "safe"  # applied by `fix` by default
    REVIEW = "needs_review"  # applied only with --include-review
    MANUAL = "manual"  # explained, never applied


class Seen(StrEnum):
    """Which side of a rename the live data has (only known with --live-metrics/--live-labels)."""

    OLD = "old"
    NEW = "new"
    BOTH = "both"
    NEITHER = "neither"


class FindingKind(StrEnum):
    METRIC_RENAME = "metric_rename"
    LABEL_RENAME = "label_rename"
    LABEL_VALUE_CHANGE = "label_value_change"
    UNIT_CHANGE = "unit_change"
    REMOVED = "removed"
    AMBIGUOUS = "ambiguous"


RULE_IDS = {
    FindingKind.METRIC_RENAME: "SCM001",
    FindingKind.LABEL_RENAME: "SCM002",
    FindingKind.LABEL_VALUE_CHANGE: "SCM003",
    FindingKind.UNIT_CHANGE: "SCM004",
    FindingKind.REMOVED: "SCM005",
    FindingKind.AMBIGUOUS: "SCM006",
}


class Edit(BaseModel):
    """Replace expression text [start, end) with `new`."""

    start: int
    end: int
    old: str
    new: str


class Finding(BaseModel):
    kind: FindingKind
    confidence: Confidence
    message: str
    old: str
    new: str | None = None
    start: int = 0
    end: int = 0
    rename_ids: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    edits: list[Edit] = Field(default_factory=list)
    strategy: str | None = None
    seen: Seen | None = None

    @property
    def rule_id(self) -> str:
        return RULE_IDS[self.kind]

    def fingerprint(self, file: str, location: str) -> str:
        """Stable short id for this finding at this location."""
        raw = f"{file}|{location}|{self.kind}|{self.old}|{self.start}"
        return hashlib.sha256(raw.encode()).hexdigest()[:10]


class ExprResult(BaseModel):
    """Analysis of one expression."""

    expr: str
    findings: list[Finding] = Field(default_factory=list)
    error: str | None = None
    label_map: dict[str, str] = Field(default_factory=dict)
    transitioned: bool = False
    result_scale: float | None = 1.0  # factor applied to result values by the fixes
