"""Data model of the rename knowledge base shipped with the package."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

SCHEMA_VERSION = 1


class Source(StrEnum):
    REGISTRY = "semconv-registry"
    MIGRATION_GUIDE = "migration-guide"


class Evidence(BaseModel):
    """Where a fact came from: an exact file and line in a tagged semconv release."""

    source: Source
    release: str
    file: str
    line: int
    url: str
    text: str = ""


class Verdict(StrEnum):
    RENAMED = "renamed"  # one-to-one rename, same meaning
    SPLIT = "split"  # one old name maps to several new names
    REMOVED = "removed"  # no replacement
    CONDITIONAL = "conditional"  # replacement depends on context (e.g. span kind)
    MOVED = "moved"  # moved to another semconv repository; the name itself is still valid
    UNCLEAR = "unclear"  # the source text does not state a single replacement


class RenameKind(StrEnum):
    METRIC = "metric"
    ATTRIBUTE = "attribute"
    ATTRIBUTE_VALUE = "attribute_value"


class MetricVariant(BaseModel):
    """A metric definition as seen in one or more releases."""

    unit: str
    instrument: str
    first_release: str
    last_release: str
    evidence: Evidence


class AttributeInfo(BaseModel):
    first_release: str
    last_release: str


class Rename(BaseModel):
    id: str
    kind: RenameKind
    old: str
    new: list[str] = Field(default_factory=list)
    verdict: Verdict
    attribute: str | None = None
    scope_metrics: list[str] = Field(default_factory=list)
    old_unit: str | None = None
    new_unit: str | None = None
    old_instrument: str | None = None
    new_instrument: str | None = None
    deprecated_in: str | None = None
    note: str = ""
    evidence: list[Evidence] = Field(default_factory=list)


class KnowledgeBase(BaseModel):
    schema_version: Literal[1] = 1
    name: str = ""  # set for internal registries; empty for upstream semantic conventions
    semconv_repository: str
    releases: list[str]
    latest_release: str
    latest_commit: str
    metrics: dict[str, list[MetricVariant]]
    attributes: dict[str, AttributeInfo]
    renames: list[Rename]
