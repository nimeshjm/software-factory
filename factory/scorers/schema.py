"""Pydantic schemas and YAML+Markdown parser for scorers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DETERMINISTIC_CHECK_NAMES = ("no_net_test_deletion", "plan_file_drift", "red_test_before_impl")
DeterministicCheckName = Literal["no_net_test_deletion", "plan_file_drift", "red_test_before_impl"]

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", re.DOTALL)


class ScorerTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agents: list[str] = Field(..., min_length=1)
    phases: list[str] = Field(..., min_length=1)

    @field_validator("agents", "phases")
    @classmethod
    def _non_empty_entries(cls, values: list[str]) -> list[str]:
        cleaned = [v.strip() for v in values]
        if any(not v for v in cleaned):
            raise ValueError("target entries must be non-empty strings")
        return cleaned


class ScorerLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1)
    score: float = Field(..., ge=0.0, le=1.0)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("label name must be non-empty")
        return s


class ScorerSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    description: str = Field(..., min_length=1)
    targets: ScorerTarget
    model: str = "cheap"
    sampling_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    passing_score: float = Field(default=0.7, ge=0.0, le=1.0)
    labels: list[ScorerLabel] = Field(..., min_length=2)
    deterministic_checks: list[DeterministicCheckName] = Field(default_factory=list)
    rubric: str = Field(..., min_length=1)

    @field_validator("slug")
    @classmethod
    def _valid_slug(cls, value: str) -> str:
        if not SLUG_RE.match(value):
            raise ValueError(f"invalid scorer slug '{value}' (expected ^[a-z0-9][a-z0-9-]*$)")
        return value

    @field_validator("description", "model", "rubric")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("field must be non-blank")
        return s

    @model_validator(mode="after")
    def _unique_labels(self) -> ScorerSpec:
        seen: set[str] = set()
        for lbl in self.labels:
            key = lbl.name.lower()
            if key in seen:
                raise ValueError(f"duplicate scorer label '{lbl.name}' (case-insensitive)")
            seen.add(key)
        return self

    def label_map(self) -> dict[str, float]:
        return {lbl.name.lower(): lbl.score for lbl in self.labels}


class JudgeVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(..., min_length=1)
    rationale: str = Field(..., max_length=2000)


class DeterministicCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check: str
    passed: bool
    detail: str
    metrics: dict[str, Any] = Field(default_factory=dict)


class ScoreResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    label: str | None = None
    score: float | None = None
    passed: bool | None = None
    passing_score: float
    rationale: str = ""
    deterministic_flags: list[str] = Field(default_factory=list)
    deterministic_details: list[DeterministicCheckResult] = Field(default_factory=list)
    model_id: str | None = None
    skipped_reason: str | None = None


class ScoreReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    agent: str
    phase: str
    skipped_reason: str | None = None
    scores: list[ScoreResult] = Field(default_factory=list)
    paid_cost_usd: float = 0.0


def parse_scorer_file(path: Path) -> ScorerSpec:
    """Parse a scorers/<slug>/scorer.md file with YAML frontmatter and Markdown rubric body."""
    raw = path.read_text(encoding="utf-8")
    m = FRONTMATTER_RE.match(raw)
    if not m:
        raise ValueError(f"{path}: missing YAML frontmatter delimited by ---")
    frontmatter_raw, body = m.group(1), m.group(2).strip()
    data = yaml.safe_load(frontmatter_raw)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: YAML frontmatter must be a mapping")
    if "rubric" in data:
        raise ValueError(f"{path}: 'rubric' comes from the Markdown body, not frontmatter")
    data["rubric"] = body
    spec = ScorerSpec.model_validate(data)
    if spec.slug != path.parent.name:
        raise ValueError(f"{path}: slug '{spec.slug}' does not match directory name '{path.parent.name}'")
    return spec


def load_scorers(scorers_dir: Path) -> list[ScorerSpec]:
    """Discover, parse, and validate all */scorer.md files under scorers_dir."""
    if not scorers_dir.is_dir():
        raise FileNotFoundError(f"scorers directory not found: {scorers_dir}")
    paths = sorted(scorers_dir.glob("*/scorer.md"))
    if not paths:
        raise ValueError(f"no */scorer.md files found under {scorers_dir}")
    specs: list[ScorerSpec] = []
    seen_slugs: set[str] = set()
    for p in paths:
        spec = parse_scorer_file(p)
        if spec.slug in seen_slugs:
            raise ValueError(f"duplicate scorer slug '{spec.slug}'")
        seen_slugs.add(spec.slug)
        specs.append(spec)
    return specs
