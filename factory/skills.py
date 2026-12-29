"""Runtime SKILL.md discovery, validation, and CLI."""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .config import ROOT, agent_phases, load_config

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_DESCRIPTION_CHARS = 200
MAX_SKILL_BODY_CHARS = 16_000
FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", re.DOTALL)


class SkillSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    description: str
    agents: list[str] = Field(default_factory=list)
    phases: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)

    @field_validator("slug")
    @classmethod
    def _valid_slug(cls, value: str) -> str:
        if not SLUG_RE.match(value):
            raise ValueError(f"invalid skill slug {value!r} (expected {SLUG_RE.pattern})")
        return value

    @field_validator("description")
    @classmethod
    def _valid_description(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("description must be non-empty")
        if "\n" in s or "\r" in s:
            raise ValueError("description must be a single line")
        if len(s) > MAX_DESCRIPTION_CHARS:
            raise ValueError(f"description exceeds {MAX_DESCRIPTION_CHARS} chars ({len(s)})")
        return s

    @field_validator("agents", "phases", "labels")
    @classmethod
    def _non_empty_entries(cls, values: list[str]) -> list[str]:
        cleaned = [v.strip() for v in values]
        if any(not v for v in cleaned):
            raise ValueError("skill filter entries must be non-empty strings")
        return cleaned


@dataclass(frozen=True)
class ResolvedSkill:
    name: str
    slug: str
    description: str
    body: str
    source: Literal["factory", "agent", "target"]
    path: Path


def parse_skill_file(path: Path, *, expected_slug: str | None = None) -> tuple[SkillSpec, str]:
    """Parse and validate a SKILL.md file's YAML frontmatter and Markdown body."""
    raw = path.read_text(encoding="utf-8")
    m = FRONTMATTER_RE.match(raw)
    if not m:
        raise ValueError(f"{path}: missing YAML frontmatter delimited by ---")
    frontmatter_raw, body_raw = m.group(1), m.group(2)
    data = yaml.safe_load(frontmatter_raw)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: YAML frontmatter must be a mapping")
    spec = SkillSpec.model_validate(data)
    target_slug = expected_slug or path.parent.name
    if spec.slug != target_slug:
        raise ValueError(f"{path}: slug {spec.slug!r} does not match expected {target_slug!r}")
    body = body_raw.strip()
    if not body:
        raise ValueError(f"{path}: skill body must be non-empty")
    if len(body) > MAX_SKILL_BODY_CHARS:
        raise ValueError(f"{path}: skill body exceeds {MAX_SKILL_BODY_CHARS} chars ({len(body)})")
    return spec, body


def _matches(spec: SkillSpec, agent: str, phase: str, label_set: set[str]) -> bool:
    if spec.agents and agent not in spec.agents:
        return False
    if spec.phases and phase not in spec.phases:
        return False
    if spec.labels and not (set(spec.labels) & label_set):
        return False
    return True


def discover_skills(
    agent: str,
    phase: str,
    labels: set[str] | None = None,
    *,
    factory_root: Path | None = None,
    inputs_dir: Path | None = None,
    max_target_chars: int = 24_000,
) -> list[ResolvedSkill]:
    """Discover applicable factory, agent-override, and target skills for (agent, phase, labels)."""
    root = factory_root or ROOT
    label_set = set(labels or ())
    by_slug: dict[str, tuple[SkillSpec, ResolvedSkill]] = {}

    factory_dir = root / "skills"
    if factory_dir.is_dir():
        for p in sorted(factory_dir.glob("*/SKILL.md")):
            spec, body = parse_skill_file(p)
            by_slug[spec.slug] = (
                spec,
                ResolvedSkill(
                    name=spec.slug,
                    slug=spec.slug,
                    description=spec.description,
                    body=body,
                    source="factory",
                    path=p,
                ),
            )

    agent_dir = root / "agents" / agent / "skills"
    if agent_dir.is_dir():
        for p in sorted(agent_dir.glob("*/SKILL.md")):
            spec, body = parse_skill_file(p)
            by_slug[spec.slug] = (
                spec,
                ResolvedSkill(
                    name=spec.slug,
                    slug=spec.slug,
                    description=spec.description,
                    body=body,
                    source="agent",
                    path=p,
                ),
            )

    factory_skills = [
        resolved
        for spec, resolved in by_slug.values()
        if _matches(spec, agent, phase, label_set)
    ]
    factory_skills.sort(key=lambda s: s.name)

    target_skills: list[ResolvedSkill] = []
    if inputs_dir is not None:
        target_dir = inputs_dir / "skills"
        if target_dir.is_dir():
            used_chars = 0
            target_root = target_dir.resolve()
            for p in sorted(target_dir.glob("*/SKILL.md")):
                if not p.is_file():
                    continue
                try:
                    if not p.resolve().is_relative_to(target_root):
                        continue
                    spec, body = parse_skill_file(p)
                except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError, ValueError):
                    continue
                if not _matches(spec, agent, phase, label_set):
                    continue
                if used_chars + len(body) > max_target_chars:
                    continue
                used_chars += len(body)
                target_skills.append(
                    ResolvedSkill(
                        name=f"target:{spec.slug}",
                        slug=spec.slug,
                        description=spec.description,
                        body=body,
                        source="target",
                        path=p,
                    )
                )
            target_skills.sort(key=lambda s: s.name)

    return factory_skills + target_skills


def validate_repo_skills(root: Path | None = None) -> list[str]:
    """Validate all factory and agent skills under root against factory.config.json."""
    repo_root = root or ROOT
    cfg_path = repo_root / "factory.config.json"
    cfg = load_config(cfg_path if cfg_path.is_file() else None)
    agents_cfg = cfg.get("agents") or {}
    configured_agents = set(agents_cfg.keys())
    valid_phases = {ph for a in agents_cfg.values() for ph in agent_phases(a)}

    candidates: list[tuple[str | None, Path]] = []
    skills_dir = repo_root / "skills"
    if skills_dir.is_dir():
        candidates.extend((None, p) for p in sorted(skills_dir.glob("*/SKILL.md")))
    agents_dir = repo_root / "agents"
    if agents_dir.is_dir():
        for p in sorted(agents_dir.glob("*/skills/*/SKILL.md")):
            candidates.append((p.parents[2].name, p))

    errors: list[str] = []
    validated: list[str] = []
    for owner_agent, p in candidates:
        try:
            if owner_agent is not None and owner_agent not in configured_agents:
                raise ValueError(f"{p}: unknown agent directory {owner_agent!r}")
            spec, _body = parse_skill_file(p)
            bad_agents = [a for a in spec.agents if a not in configured_agents]
            if bad_agents:
                raise ValueError(f"{p}: unknown agent(s) {bad_agents}")
            bad_phases = [ph for ph in spec.phases if ph not in valid_phases]
            if bad_phases:
                raise ValueError(f"{p}: unknown phase(s) {bad_phases}")
            label = f"{owner_agent}/{spec.slug}" if owner_agent else spec.slug
            validated.append(label)
        except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError, ValueError) as exc:
            errors.append(str(exc))

    if errors:
        raise ValueError("\n".join(errors))
    return validated


def _cmd_validate(args: argparse.Namespace) -> int:
    root = Path(args.root)
    try:
        validated = validate_repo_skills(root)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1
    summary = ", ".join(validated) if validated else "none"
    print(f"validated {len(validated)} skill(s): {summary}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory.skills")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate skills/*/SKILL.md and agents/*/skills/*/SKILL.md")
    p_val.add_argument("--root", default=str(ROOT))
    p_val.set_defaults(func=_cmd_validate)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
