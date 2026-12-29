"""CI prompt budget guardrails: deterministic fixed turn-1 token ceilings per (agent, phase)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from factory.config import agent_phases, apply_spike_model, load_config, load_profile, resolve_run_spec
from factory.guards.prompt_stats import measure_fixed_prompt
from factory.prompts import build_task_message, load_system_prompt, split_context
from factory.run import inline_context_for, tools_for_run
from factory.schemas.target_profile import TargetProfile
from factory.skills import discover_skills
from factory.tools.registry import build_tools

ROOT = Path(__file__).resolve().parent.parent

# Fixed turn-1 prompt ceilings (system + tool_specs + task_message), calibrated at ~15% headroom
# above the deterministic baseline fixture, rounded up to the nearest 100 tokens.
FIXED_PROMPT_BUDGETS: dict[tuple[str, str], int] = {
    ("triage", "triage"): 5_700,
    ("builder", "research"): 5_800,
    ("builder", "plan"): 5_500,
    ("builder", "implement"): 7_200,
    ("builder", "revise"): 5_100,
    ("bug-fixer", "research"): 5_400,
    ("bug-fixer", "plan"): 4_900,
    ("bug-fixer", "implement"): 5_700,
    ("bug-fixer", "revise"): 5_100,
    ("reviewer", "review"): 6_000,
    ("verifier", "verify"): 4_400,
    ("incident-responder", "respond"): 4_800,
    ("security-triage", "triage"): 4_400,
}

SPIKE_IMPLEMENT_BUDGET: int = 7_500


def _build_turn1_fixture(tmp_path: Path, agent: str, phase: str, labels: list[str]) -> tuple[Path, Path, Path, TargetProfile]:
    inputs = tmp_path / "inputs"
    ctx_dir = inputs / "context"
    out_dir = tmp_path / "out"
    ws_dir = tmp_path / "work"
    ctx_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "src").mkdir(parents=True, exist_ok=True)
    (ws_dir / "tests").mkdir(parents=True, exist_ok=True)

    raw_profile = yaml.safe_load((ROOT / "templates" / "target" / "factory.yml").read_text(encoding="utf-8"))
    validated = TargetProfile.model_validate(raw_profile)
    (inputs / "factory.json").write_text(validated.model_dump_json(indent=2) + "\n", encoding="utf-8")
    profile = load_profile(inputs)

    (ws_dir / "src" / "service.py").write_text(
        '"""Service layer cache helpers."""\n\n'
        "from __future__ import annotations\n\n\n"
        "class ItemCache:\n"
        '    """In-memory bounded lookup cache."""\n\n'
        "    def __init__(self, max_items: int = 128) -> None:\n"
        "        self._max_items = max_items\n"
        "        self._store: dict[str, str] = {}\n\n"
        "    def get(self, key: str) -> str | None:\n"
        "        return self._store.get(key)\n\n"
        "    def put(self, key: str, value: str) -> None:\n"
        "        if len(self._store) >= self._max_items and key not in self._store:\n"
        "            oldest = next(iter(self._store))\n"
        "            del self._store[oldest]\n"
        "        self._store[key] = value\n",
        encoding="utf-8",
    )
    (ws_dir / "tests" / "test_service.py").write_text(
        '"""Unit tests for ItemCache."""\n\n'
        "from src.service import ItemCache\n\n\n"
        "def test_put_and_get() -> None:\n"
        "    cache = ItemCache(max_items=2)\n"
        '    cache.put("a", "1")\n'
        '    cache.put("b", "2")\n'
        '    cache.put("c", "3")\n'
        '    assert cache.get("a") is None\n'
        '    assert cache.get("b") == "2"\n'
        '    assert cache.get("c") == "3"\n',
        encoding="utf-8",
    )

    (inputs / "run.json").write_text(
        json.dumps(
            {
                "run_id": "run-0001",
                "agent": agent,
                "phase": phase,
                "dry_run": True,
                "trigger": "cron",
                "target_repo": "example-org/example-app",
                "issue_number": 42,
                "pr_number": 108,
                "commit_sha": "abc1234def567890",
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    issue_labels = labels if labels else ["feature", "size:S", "risk:low", "status:backlog"]
    plan_comment_body = (
        "<!-- factory:plan -->\n"
        '<!-- factory:plan-files {"files": ["src/service.py", "tests/test_service.py"]} -->\n'
        "### Plan at a glance\n"
        "- Files: `src/service.py`, `tests/test_service.py`\n"
        "- Summary: Add bounded FIFO eviction to `ItemCache`."
    )
    (inputs / "issue.json").write_text(
        json.dumps(
            {
                "number": 42,
                "title": "Add bounded eviction to ItemCache",
                "body": (
                    "The service cache grows without bound under sustained read traffic.\n\n"
                    "## Acceptance criteria\n"
                    "- Enforce `max_items` capacity by evicting the oldest entry.\n"
                    "- Cover eviction order in `tests/test_service.py`."
                ),
                "state": "OPEN",
                "createdAt": "2026-12-01T10:00:00Z",
                "author": {"login": "octocat"},
                "authorAssociation": "OWNER",
                "labels": issue_labels,
                "comments": [
                    {
                        "author": {"login": "octocat"},
                        "authorAssociation": "OWNER",
                        "body": "Keep the implementation dependency-free.",
                        "createdAt": "2026-12-01T10:05:00Z",
                    },
                    {
                        "author": {"login": "app/factory-bot"},
                        "authorAssociation": "NONE",
                        "body": plan_comment_body,
                        "createdAt": "2026-12-01T10:15:00Z",
                    },
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    review_body = (
        "<!-- factory:review -->\n"
        "| Check | Status | Detail |\n"
        "| --- | --- | --- |\n"
        "| Tests | fail | Missing edge case for capacity=1 |\n"
        "| Scope | pass | Matches planned files |\n\n"
        "request_changes: Add a capacity=1 test in tests/test_service.py."
    )
    pr_diff = (
        "diff --git a/src/service.py b/src/service.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/src/service.py\n"
        "+++ b/src/service.py\n"
        "@@ -10,4 +10,7 @@ class ItemCache:\n"
        "     def put(self, key: str, value: str) -> None:\n"
        "+        if len(self._store) >= self._max_items and key not in self._store:\n"
        "+            oldest = next(iter(self._store))\n"
        "+            del self._store[oldest]\n"
        "         self._store[key] = value\n"
    )
    (inputs / "pr.json").write_text(
        json.dumps(
            {
                "number": 108,
                "title": "feat(#42): add bounded eviction to ItemCache",
                "body": "Implements bounded FIFO eviction for `ItemCache`.\n\nCloses #42",
                "author": "app/factory-bot",
                "authorAssociation": "NONE",
                "labels": ["autonomy:dark"],
                "headRefName": "feat/42-bounded-cache",
                "baseRefName": "main",
                "isDraft": False,
                "mergeable": "MERGEABLE",
                "files": [
                    {"path": "src/service.py", "additions": 3, "deletions": 0, "changeType": "MODIFIED"},
                    {"path": "tests/test_service.py", "additions": 9, "deletions": 0, "changeType": "MODIFIED"},
                ],
                "diff": pr_diff,
                "checks": [
                    {"name": "unit-tests", "status": "COMPLETED", "conclusion": "FAILURE"},
                    {"name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"},
                ],
                "reviews": [{"author": "app/factory-bot", "state": "COMMENTED"}],
                "reviewThreads": [
                    {
                        "id": "RT_001",
                        "isResolved": False,
                        "path": "tests/test_service.py",
                        "body": "Please also test capacity=1 eviction.",
                    }
                ],
                "plan_comment": plan_comment_body,
                "factory_review": {
                    "body": review_body,
                    "commit_id": "abc1234def567890",
                    "submitted_at": "2026-12-01T11:00:00Z",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    (inputs / "issues.json").write_text(
        json.dumps(
            [
                {
                    "number": 39,
                    "title": "Normalize config loading errors",
                    "labels": ["bug", "size:S", "priority:2"],
                    "state": "OPEN",
                    "authorAssociation": "OWNER",
                    "body_excerpt": "Raise ValueError when required config keys are missing.",
                },
                {
                    "number": 40,
                    "title": "Document local test command",
                    "labels": ["chore", "size:S", "priority:3"],
                    "state": "OPEN",
                    "authorAssociation": "MEMBER",
                    "body_excerpt": "Add local pytest instructions to README.",
                },
                {
                    "number": 42,
                    "title": "Add bounded eviction to ItemCache",
                    "labels": issue_labels,
                    "state": "OPEN",
                    "authorAssociation": "OWNER",
                    "body_excerpt": "Enforce max_items capacity on ItemCache.",
                },
            ],
            indent=2,
        ),
        encoding="utf-8",
    )

    (inputs / "prs.json").write_text(
        json.dumps(
            [
                {
                    "number": 107,
                    "title": "fix(#39): raise ValueError on missing config",
                    "author": "app/factory-bot",
                    "labels": ["autonomy:dark"],
                    "headRefName": "fix/39-config-errors",
                    "createdAt": "2026-11-30T16:00:00Z",
                },
                {
                    "number": 108,
                    "title": "feat(#42): add bounded eviction to ItemCache",
                    "author": "app/factory-bot",
                    "labels": ["autonomy:dark"],
                    "headRefName": "feat/42-bounded-cache",
                    "createdAt": "2026-12-01T10:30:00Z",
                },
            ],
            indent=2,
        ),
        encoding="utf-8",
    )

    (inputs / "deploy.json").write_text(
        json.dumps(
            {
                "expected_sha": "abc1234def567890",
                "observed_sha": "abc1234def567890",
                "matched": True,
                "elapsed_s": 42,
                "version_url": "https://example.com/version",
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    (inputs / "smoke.json").write_text(
        json.dumps(
            {
                "passed": True,
                "tests": [
                    {"name": "GET /", "status": "passed", "error": None},
                    {"name": "GET /health", "status": "passed", "error": None},
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    (inputs / "honeycomb.json").write_text(
        json.dumps(
            {
                "enabled": True,
                "liveness": {"events": 120, "min_events": 1, "passed": True, "window_minutes": 120},
                "errors": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    feed_ok = {"available": True, "status": 200, "message": None}
    (inputs / "security.json").write_text(
        json.dumps(
            {
                "feeds": {
                    "code_scanning": feed_ok,
                    "dependabot": feed_ok,
                    "secret_scanning": feed_ok,
                },
                "code_scanning": [
                    {
                        "number": 1,
                        "rule": {"id": "py/unused-import", "severity": "warning"},
                        "path": "src/service.py",
                        "line": 1,
                    }
                ],
                "dependabot": [],
                "secret_scanning": {"count": 0, "types": []},
                "dependabot_prs": [],
                "tracked_issues": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    (ctx_dir / "conventions.md").write_text(
        "# Coding Conventions\n\n"
        "- Use Python 3.13 type annotations and `from __future__ import annotations`.\n"
        "- Keep functions small, pure where possible, and covered by unit tests.\n"
        "- Never hardcode credentials or environment secrets in source files.\n",
        encoding="utf-8",
    )
    (ctx_dir / "architecture.md").write_text(
        "# Service Architecture\n\n"
        "- `src/service.py` owns domain cache and lookup utilities.\n"
        "- `tests/` contains fast deterministic unit tests runnable offline.\n",
        encoding="utf-8",
    )

    (out_dir / "research.md").write_text(
        "# Research\n\n"
        "`ItemCache` in `src/service.py` currently stores keys in an unbounded `dict`.\n"
        "Python dicts preserve insertion order, so FIFO eviction needs no extra dependencies.\n",
        encoding="utf-8",
    )
    (out_dir / "plan.md").write_text(
        "# Plan\n\n"
        "1. Evict the oldest key in `ItemCache.put` when `len(self._store) >= self._max_items`.\n"
        "2. Add unit tests in `tests/test_service.py` verifying FIFO eviction.\n",
        encoding="utf-8",
    )

    return inputs, out_dir, ws_dir, profile


def _measure_turn1(tmp_path: Path, agent: str, phase: str, labels: list[str]) -> dict[str, int]:
    cfg = load_config()
    inputs, out_dir, ws_dir, profile = _build_turn1_fixture(tmp_path, agent, phase, labels)
    spec = apply_spike_model(cfg, resolve_run_spec(cfg, agent, phase), labels)
    inline_ctx = inline_context_for(spec.context, phase)
    skills = discover_skills(agent, phase, set(labels), factory_root=ROOT)
    tool_names = tools_for_run(
        agent,
        phase,
        spec.tools,
        set(labels),
        bool(split_context(inputs, profile, inline_ctx)[1]),
        has_skills=bool(skills),
    )

    system_prompt = load_system_prompt(agent, phase, profile=profile)
    tool_specs = [t.tool_spec for t in build_tools(tool_names)]
    task_message = build_task_message(
        inputs,
        agent,
        phase,
        [out_dir],
        profile,
        context_globs=inline_ctx,
        workspace=ws_dir,
        skills=skills,
    )
    return measure_fixed_prompt(system_prompt, tool_specs, task_message)


def assert_prompt_within_budget(
    agent: str,
    phase: str,
    metrics: dict[str, int],
    ceiling: int,
) -> None:
    """Assert fixed turn-1 prompt total_tokens <= ceiling, with component breakdown on failure."""
    total = metrics["total_tokens"]
    if total > ceiling:
        raise AssertionError(
            f"Fixed turn-1 prompt budget exceeded for ({agent!r}, {phase!r}): "
            f"total_tokens={total} > ceiling={ceiling} "
            f"(system_tokens={metrics['system_tokens']}, "
            f"tools_tokens={metrics['tools_tokens']}, "
            f"task_tokens={metrics['task_tokens']})"
        )


def test_all_configured_agent_phases_have_prompt_budget() -> None:
    cfg = load_config()
    all_configured_pairs = {
        (agent, phase)
        for agent, agent_cfg in cfg["agents"].items()
        for phase in agent_phases(agent_cfg)
    }
    assert set(FIXED_PROMPT_BUDGETS) == all_configured_pairs


BUDGET_CASES = [
    pytest.param(agent, phase, [], ceiling, id=f"{agent}/{phase}")
    for (agent, phase), ceiling in FIXED_PROMPT_BUDGETS.items()
] + [
    pytest.param("builder", "implement", ["spike"], SPIKE_IMPLEMENT_BUDGET, id="builder/implement[spike]"),
]


@pytest.mark.parametrize("agent,phase,labels,ceiling", BUDGET_CASES)
def test_fixed_turn1_prompt_within_budget(
    tmp_path: Path,
    agent: str,
    phase: str,
    labels: list[str],
    ceiling: int,
) -> None:
    metrics = _measure_turn1(tmp_path, agent, phase, labels)
    assert_prompt_within_budget(agent, phase, metrics, ceiling)


def test_builder_implement_non_spike_drops_web_tool_tokens(tmp_path: Path) -> None:
    non_spike = _measure_turn1(tmp_path / "non_spike", "builder", "implement", [])
    spike = _measure_turn1(tmp_path / "spike", "builder", "implement", ["spike"])
    assert non_spike["tools_tokens"] < spike["tools_tokens"]


def test_prompt_budget_fails_when_ceiling_breached(tmp_path: Path) -> None:
    metrics = _measure_turn1(tmp_path, "verifier", "verify", [])
    with pytest.raises(
        AssertionError,
        match=r"verifier.*verify.*total_tokens=.*ceiling=.*system_tokens=.*tools_tokens=.*task_tokens=",
    ):
        assert_prompt_within_budget("verifier", "verify", metrics, metrics["total_tokens"] - 1)
