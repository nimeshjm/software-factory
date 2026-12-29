"""load_skill: load an on-demand SKILL.md playbook registered for the current run."""

from __future__ import annotations

from strands import tool

from ..skills import ResolvedSkill

_SKILLS: dict[str, ResolvedSkill] = {}


def set_skills(skills: list[ResolvedSkill] | None) -> None:
    """Register the discovered runtime skills for the active run."""
    _SKILLS.clear()
    for skill in skills or ():
        _SKILLS[skill.name] = skill


def skill_names() -> list[str]:
    """Return registered skill names in discovery order."""
    return list(_SKILLS.keys())


@tool
def load_skill(name: str) -> str:
    """Load an on-demand playbook listed under "Available skills" in the task message.

    Args:
        name: Skill name exactly as listed, e.g. "spike-research" or "target:my-skill".
    """
    skill = _SKILLS.get(name)
    if skill is None:
        avail = ", ".join(skill_names()) or "none"
        return f"error: unknown skill {name!r}; available: {avail}"
    if skill.source == "target":
        from ..prompts import untrusted

        return untrusted(f"skill:{skill.slug}", skill.body)
    return skill.body
