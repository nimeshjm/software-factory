"""Pydantic schemas and loader for benchmark suites and tasks."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..config import ROOT, load_config, resolve_run_spec
from ..scorers.schema import load_scorers

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class BenchmarkConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: dict[str, dict[str, Any]] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)
    prompts_root: str | None = None
    fake_model: bool = False
    fake_script: str | dict[str, str] | None = None


class BenchmarkSuite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    name: str = Field(..., min_length=1)
    target_repo: str = Field(..., min_length=1)
    repo_path: str | None = None
    budget_cap_usd: float = Field(default=0.0, ge=0.0)
    configurations: dict[str, BenchmarkConfig] = Field(..., min_length=1)
    scorers: list[str] = Field(default_factory=list)


class TaskExpectations(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stop_reason_in: list[str] | None = None
    proposal_valid: bool | None = None
    checks_passed: bool | None = None
    max_diff_files: int | None = Field(default=None, ge=0)
    max_diff_lines: int | None = Field(default=None, ge=0)
    max_total_tokens: int | None = Field(default=None, ge=0)
    max_model_calls: int | None = Field(default=None, ge=0)
    forbid_net_test_deletion: bool = False
    forbidden_paths: list[str] = Field(default_factory=list)


class BenchmarkTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    description: str = Field(..., min_length=1)
    agent: str = Field(..., min_length=1)
    phases: list[str] = Field(..., min_length=1)
    starting_ref: str
    inputs_dir: str = Field(..., min_length=1)
    expected: TaskExpectations = Field(default_factory=TaskExpectations)

    @field_validator("slug")
    @classmethod
    def _valid_slug(cls, value: str) -> str:
        if not SLUG_RE.match(value):
            raise ValueError(f"invalid task slug '{value}' (expected ^[a-z0-9][a-z0-9-]*$)")
        return value

    @field_validator("starting_ref")
    @classmethod
    def _valid_sha40(cls, value: str) -> str:
        if not SHA40_RE.match(value):
            raise ValueError(f"starting_ref must be a strict 40-char lowercase hex SHA (got '{value}')")
        return value


def _load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected YAML mapping")
    return data


def _verify_ref_in_repo(repo_source: Path, ref: str) -> None:
    if repo_source.is_file():
        r = subprocess.run(
            ["git", "bundle", "list-heads", str(repo_source)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if r.returncode != 0:
            raise ValueError(f"invalid git bundle {repo_source}: {r.stderr.strip()}")
        # Bundle heads might point at a descendant of ref; verify directly only if list-heads doesn't error.
        # Full commit presence is strictly enforced when checking out the detached clone.
        return
    if repo_source.is_dir():
        r = subprocess.run(
            ["git", "-C", str(repo_source), "cat-file", "-e", f"{ref}^{{commit}}"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if r.returncode != 0:
            raise ValueError(f"starting_ref {ref} not found in repo {repo_source}")


def load_suite(
    suite_dir: Path,
    *,
    config: dict[str, Any] | None = None,
    scorers_dir: Path | None = None,
) -> tuple[BenchmarkSuite, list[BenchmarkTask]]:
    """Load and validate suite.yaml and all tasks/*.yaml under suite_dir."""
    suite_dir = Path(suite_dir)
    suite_file = suite_dir / "suite.yaml"
    if not suite_file.is_file():
        raise FileNotFoundError(f"suite.yaml not found in {suite_dir}")
    suite = BenchmarkSuite.model_validate(_load_yaml(suite_file))

    tasks_dir = suite_dir / "tasks"
    if not tasks_dir.is_dir():
        raise FileNotFoundError(f"tasks/ directory not found in {suite_dir}")
    task_files = sorted(tasks_dir.glob("*.yaml"))
    if not task_files:
        raise ValueError(f"no tasks/*.yaml files found in {tasks_dir}")

    cfg = config if config is not None else load_config()
    if suite.scorers:
        resolved_scorers_dir = (
            Path(scorers_dir)
            if scorers_dir is not None
            else (ROOT / str((cfg.get("scorers") or {}).get("dir") or "scorers"))
        )
        available = {s.slug for s in load_scorers(resolved_scorers_dir)}
        missing = [slug for slug in suite.scorers if slug not in available]
        if missing:
            raise ValueError(f"suite references unknown scorer(s): {', '.join(missing)}")

    repo_source: Path | None = None
    if suite.repo_path:
        cand = (suite_dir / suite.repo_path).resolve()
        if cand.exists():
            repo_source = cand

    suite_root = suite_dir.resolve()
    tasks: list[BenchmarkTask] = []
    seen_slugs: set[str] = set()
    for tf in task_files:
        task = BenchmarkTask.model_validate(_load_yaml(tf))
        if task.slug != tf.stem:
            raise ValueError(f"{tf}: task slug '{task.slug}' does not match filename '{tf.stem}'")
        if task.slug in seen_slugs:
            raise ValueError(f"duplicate task slug '{task.slug}'")
        seen_slugs.add(task.slug)

        for phase in task.phases:
            resolve_run_spec(cfg, task.agent, phase)

        inputs_path = (suite_dir / task.inputs_dir).resolve()
        if not inputs_path.is_relative_to(suite_root):
            raise ValueError(f"{tf}: inputs_dir '{task.inputs_dir}' escapes suite directory")
        if not inputs_path.is_dir():
            raise ValueError(f"{tf}: inputs_dir not found: {inputs_path}")

        if repo_source is not None:
            _verify_ref_in_repo(repo_source, task.starting_ref)

        tasks.append(task)

    return suite, tasks
