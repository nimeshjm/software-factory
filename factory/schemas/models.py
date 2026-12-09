"""Pydantic models for agent proposals and run results (see CONTRACTS.md)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore")


# --- triage ---------------------------------------------------------------
class TriageIssueUpdate(_Base):
    number: int
    labels_add: list[str] = Field(default_factory=list)
    labels_remove: list[str] = Field(default_factory=list)
    comment: str | None = None


class TriageNewIssue(_Base):
    title: str
    body: str
    labels: list[str] = Field(default_factory=list)
    parent: int | None = None


class TriageProposal(_Base):
    """Triage result: label changes, comments and any child issues to create."""

    issues: list[TriageIssueUpdate] = Field(default_factory=list)
    new_issues: list[TriageNewIssue] = Field(default_factory=list)
    summary: str


# --- builder / bug-fixer phases -------------------------------------------
class ResearchArtifact(_Base):
    """Research phase output: relevant files, reusable utilities, flagged callers."""

    research_md: str


class PlanSplitIssue(_Base):
    """A size:S child issue proposed during planning when the story exceeds size:S."""

    title: str
    body: str
    labels: list[str] = Field(default_factory=list)


class PlanArtifact(_Base):
    """Plan phase output: implementation plan with files, steps and risks."""

    plan_md: str
    files: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    risk_notes: list[str] = Field(default_factory=list)
    needs_human: bool = False
    split_issues: list[PlanSplitIssue] = Field(default_factory=list)


class BuildProposal(_Base):
    """Implement phase output: what was committed on the branch."""

    branch: str
    title: str
    body: str
    files: list[str] = Field(default_factory=list)
    checks_passed: bool
    notes: str = ""
    findings_md: str | None = None


# --- reviewer --------------------------------------------------------------
class AgentCheck(_Base):
    name: str
    status: Literal["pass", "fail", "na"]
    detail: str = ""


class InlineComment(_Base):
    path: str
    line: int
    body: str


class CiFix(_Base):
    attempted: bool = False
    commit_message: str | None = None


class ReviewProposal(_Base):
    """Review result in the split template: agent checks plus questions for the human."""

    verdict: Literal["approve", "request_changes", "comment", "needs_human"]
    agent_checks: list[AgentCheck] = Field(default_factory=list)
    questions_for_human: list[str] = Field(default_factory=list)
    inline_comments: list[InlineComment] = Field(default_factory=list)
    summary_md: str
    ci_fix: CiFix = Field(default_factory=CiFix)


# --- verifier --------------------------------------------------------------
class VerifyBug(_Base):
    title: str
    body: str
    labels: list[str] = Field(default_factory=list)


class VerifyProposal(_Base):
    """Post-deploy verification result."""

    outcome: Literal["pass", "fail", "skipped"]
    evidence_md: str
    bug: VerifyBug | None = None
    pr_comment: str | None = None


# --- incident responder ------------------------------------------------------
class Incident(_Base):
    signature: str
    title: str
    body: str
    priority: Literal[1, 2, 3]
    labels: list[str] = Field(default_factory=list)
    existing_issue: int | None = None


class IncidentProposal(_Base):
    """Incident responder result: deduped incidents grouped by error signature."""

    incidents: list[Incident] = Field(default_factory=list)
    summary: str


# --- security triage ---------------------------------------------------------
class SecurityFinding(_Base):
    source: Literal["code_scanning", "dependabot", "secret_scanning"]
    signature: str
    alert_numbers: list[int]
    title: str
    body: str
    priority: Literal[1, 2, 3]
    labels: list[str] = Field(default_factory=list)
    existing_issue: int | None = None

    @field_validator("body")
    @classmethod
    def _real_newlines(cls, v: str) -> str:
        """flash-lite sometimes writes the two characters backslash-n instead of a line break; unescape when the body has no real newline."""
        if "\n" not in v and "\\n" in v:
            v = v.replace("\\n", "\n")
        return v


class SecurityResolved(_Base):
    issue: int
    signature: str
    note: str


class SecurityProposal(_Base):
    """Security triage result: one finding per alert signature, plus tracked issues whose alert is gone."""

    findings: list[SecurityFinding] = Field(default_factory=list)
    resolved: list[SecurityResolved] = Field(default_factory=list)
    summary: str


# --- run result ------------------------------------------------------------
class Usage(_Base):
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


class GuardEvent(_Base):
    guard: str
    rule: str
    detail: str = ""
    ts: str


class ToolCall(_Base):
    name: str
    target: str = ""
    status: Literal["ok", "error", "blocked"]
    http_status: int | None = None
    result_chars: int = 0  # size of the result as it entered the context (after truncation)
    ts: str


class ModelSwitch(_Base):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    from_model: str = Field(alias="from")
    to: str
    reason: str

    @model_serializer
    def _dump(self) -> dict[str, str]:
        return {"from": self.from_model, "to": self.to, "reason": self.reason}


class RunResult(_Base):
    run_id: str
    agent: str
    phase: str
    success: bool
    stop_reason: str
    model_calls: int = 0
    usage: Usage = Field(default_factory=Usage)
    cycles: int = 0
    duration_s: float = 0.0
    guard_events: list[GuardEvent] = Field(default_factory=list)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    throttles: int = 0
    model_ids_used: list[str] = Field(default_factory=list)
    model_switches: list[ModelSwitch] = Field(default_factory=list)
    paid_cost_usd: float = 0.0  # estimated spend on the paid key (billing.prices_usd_per_m)
    paid_allowance_usd: float = 0.0  # what this phase was allowed to spend on the paid key
    key_tiers_used: list[str] = Field(default_factory=list)  # "free", "paid", "default", in order of first use
    free_key: bool = False  # a free-tier key was configured for the run
    error: str | None = None
    dry_run: bool = False
