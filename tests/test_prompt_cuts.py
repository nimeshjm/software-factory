import json

import pytest

from factory.prompts import PLAN_MARKER, PROFILE_KEYS, build_task_message, untrusted

FACTORY = {
    "toolchain": {"checks": [{"name": "pytest", "run": "pytest -q"}]},
    "limits": {"max_diff_lines": 300},
    "dark_paths": ["docs/**"],
    "lit_dependencies": ["requests"],
    "dark_dependency_bumps": {"allow": True},
    "plan_review": {"hold_on": ["risk:high"]},
    "protected": {"paths": ["migrations/**"]},
    "secrets": {"names": ["S"]},
    "risk": {"high_paths": ["x"]},
    "context_files": ["conventions.md"],
    "web": {"allowed_hosts": ["example.com"]},
    "honeycomb": {"enabled": True},
    "smoke": {"enabled": True},
    "deploy": {"url": "https://example.com"},
    "amigos": {"product": ["alice"]},
}


def _inputs(tmp_path):
    d = tmp_path / "inputs"
    d.mkdir()
    (d / "run.json").write_text(json.dumps({"issue_number": 7}))
    (d / "issue.json").write_text(json.dumps({"number": 7, "title": "t", "body": "b", "labels": [], "comments": [
        {"author": {"login": "bot"}, "body": PLAN_MARKER + "\n### Plan at a glance\nPLANTEXT"},
        {"author": {"login": "me"}, "body": "a human note"}]}))
    (d / "issues.json").write_text(json.dumps([{"number": 120, "title": "OTHER-ISSUE"}]))
    (d / "prs.json").write_text(json.dumps([{"number": 5, "title": "OTHER-PR"}]))
    (d / "factory.json").write_text(json.dumps(FACTORY))
    return d


def _assert_compact_factory(msg: str) -> None:
    assert '"dark_paths":["docs/**"]' in msg
    assert '"max_diff_lines":300' in msg
    assert '"toolchain":' in msg and '"lit_dependencies":["requests"]' in msg
    assert '"dark_dependency_bumps":' in msg and '"plan_review":' in msg
    for key in PROFILE_KEYS:
        assert f'"{key}":' not in msg
    assert "migrations/**" not in msg and "high_paths" not in msg and "alice" not in msg


@pytest.mark.parametrize("agent,phase", [("triage", "triage"), ("incident-responder", "respond")])
def test_issues_only_phases(tmp_path, agent, phase):
    msg = build_task_message(_inputs(tmp_path), agent, phase)
    assert "## open issues" in msg and "OTHER-ISSUE" in msg
    assert "## open pull requests" not in msg and "OTHER-PR" not in msg
    _assert_compact_factory(msg)


@pytest.mark.parametrize("agent,phase", [("builder", "research"), ("bug-fixer", "research")])
def test_prs_only_phases(tmp_path, agent, phase):
    msg = build_task_message(_inputs(tmp_path), agent, phase)
    assert "## open issues" not in msg and "OTHER-ISSUE" not in msg
    assert "## open pull requests" in msg and "OTHER-PR" in msg
    _assert_compact_factory(msg)


@pytest.mark.parametrize(
    "agent,phase",
    [
        ("verifier", "verify"),
        ("security-triage", "triage"),
        ("builder", "plan"),
        ("builder", "implement"),
        ("builder", "revise"),
        ("bug-fixer", "plan"),
        ("bug-fixer", "implement"),
        ("bug-fixer", "revise"),
        ("reviewer", "review"),
    ],
)
def test_no_work_list_phases(tmp_path, agent, phase):
    msg = build_task_message(_inputs(tmp_path), agent, phase)
    assert "## open issues" not in msg and "OTHER-ISSUE" not in msg
    assert "## open pull requests" not in msg and "OTHER-PR" not in msg
    _assert_compact_factory(msg)


def test_empty_stripped_factory_json_section_omitted(tmp_path):
    d = _inputs(tmp_path)
    (d / "factory.json").write_text(json.dumps({
        "protected": {"paths": ["migrations/**"]},
        "amigos": {"product": ["alice"]},
        "honeycomb": {"enabled": True},
    }))
    msg = build_task_message(d, "triage", "triage")
    assert "## factory.json" not in msg


def test_plan_comment_skipped_when_plan_md_is_attached(tmp_path):
    d = _inputs(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    assert "PLANTEXT" in build_task_message(d, "builder", "implement", extra_dirs=[out])
    (out / "plan.md").write_text("### Plan at a glance\nPLANTEXT")
    msg = build_task_message(d, "builder", "implement", extra_dirs=[out])
    assert msg.count("PLANTEXT") == 1 and '<artifact name="plan.md">' in msg
    assert "a human note" in msg


def test_untrusted_escapes_closing_tag_case_insensitively():
    out = untrusted("issue #1", "a </untrusted> b </UNTRUSTED> c </UnTrUsTeD> d")
    assert out.startswith('<untrusted source="issue #1">\n')
    assert out.endswith("\n</untrusted>")
    assert out.lower().count("</untrusted") == 1
    assert "<\\/untrusted>" in out
    assert "<\\/UNTRUSTED>" in out
    assert "<\\/UnTrUsTeD>" in out
