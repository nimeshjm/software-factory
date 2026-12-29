import json
import logging
import warnings

import pytest
from pydantic import ValidationError

from factory import config as C
from factory.prompts import PLACEHOLDER, build_task_message, load_system_prompt, render_target_profile
from factory.schemas import ALL_MODELS, dump_schemas
from factory.schemas import main as schemas_main
from factory.schemas.target_profile import TargetProfile


def test_defaults():
    p = TargetProfile()
    assert p.limits.max_diff_lines == 300 and p.limits.max_diff_files == 8 and p.limits.max_plan_files == 3
    assert p.context_files == ["AGENTS.md", ".agents/*.md", "docs/product-spec.md"]
    assert p.deploy.workflow_name == "Deploy" and p.deploy.branch is None
    assert p.smoke.version is None and p.smoke.expect.status == 200
    assert p.honeycomb.enabled is False and p.honeycomb.liveness.window_minutes == 120
    assert p.honeycomb.errors.window_minutes == 1440 and p.toolchain.checks == []


def test_extra_forbidden_everywhere():
    for bad in ({"nope": 1}, {"toolchain": {"nope": 1}}, {"smoke": {"expect": {"x": 1}}},
                {"honeycomb": {"errors": {"x": 1}}}, {"toolchain": {"checks": [{"name": "a", "run": "b", "x": 1}]}}):
        with pytest.raises(ValidationError):
            TargetProfile.model_validate(bad)


def test_length_caps():
    with pytest.raises(ValidationError):
        TargetProfile.model_validate({"risk": {"never_do": ["x" * 401]}})
    with pytest.raises(ValidationError):
        TargetProfile.model_validate({"risk": {"never_do": ["x"] * 51}})
    TargetProfile.model_validate({"risk": {"never_do": ["x" * 400] * 50}})


def test_bad_regex_rejected():
    with pytest.raises(ValidationError):
        TargetProfile.model_validate({"protected": {"commands": ["("]}})
    with pytest.raises(ValidationError):
        TargetProfile.model_validate({"secrets": {"patterns": ["["]}})


def test_null_sections_use_defaults():
    p = TargetProfile.model_validate({"toolchain": None, "smoke": {"version": None}})
    assert p.toolchain.checks == []


def test_legacy_version_path_migrates_with_warning():
    with pytest.warns(DeprecationWarning, match="version_path"):
        p = TargetProfile.model_validate({"smoke": {"version_path": "/version", "paths": ["/"]}})
    v = p.smoke.version
    assert (v.path, v.sha_field, v.auth_header) == ("/version", "sha", "x-dashboard-token")
    assert p.smoke.paths == ["/"]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        TargetProfile.model_validate(json.loads(p.model_dump_json()))  # normalised form has no legacy key


def test_schema_dump_includes_profile(tmp_path):
    assert "TargetProfile" in ALL_MODELS
    dump_schemas(tmp_path)
    assert (tmp_path / "TargetProfile.schema.json").is_file()


def test_load_profile(tmp_path):
    with pytest.raises(C.ProfileError, match="missing"):
        C.load_profile(tmp_path)
    (tmp_path / "factory.json").write_text("{not json")
    with pytest.raises(C.ProfileError, match="not valid JSON"):
        C.load_profile(tmp_path)
    (tmp_path / "factory.json").write_text('{"limits": {"max_diff_lines": "x"}}')
    with pytest.raises(C.ProfileError, match="max_diff_lines"):
        C.load_profile(tmp_path)
    (tmp_path / "factory.json").write_text('{"dark_paths": ["docs/**"]}')
    assert C.load_profile(tmp_path).dark_paths == ["docs/**"]


def test_factory_config_shape():
    cfg = C.load_config()
    assert set(cfg["honeycomb"]) == {"api_base", "mcp_url"}
    assert cfg["allowed_hosts"] and cfg["factory"]["app_slug"] and cfg["factory"]["ref"]


YAML = """
dark_paths: [docs/**]
toolchain:
  runtime: {python: "3.12"}
  checks:
    - {name: test, run: pytest -q}
smoke:
  version_path: /version
"""


def test_validate_profile_cli_yaml_and_write(tmp_path, capsys):
    f = tmp_path / "factory.yml"
    f.write_text(YAML)
    with pytest.warns(DeprecationWarning):
        assert schemas_main(["validate-profile", "--file", str(f)]) == 0
    assert f.read_text() == YAML  # no --write: untouched
    with pytest.warns(DeprecationWarning):
        assert schemas_main(["validate-profile", "--file", str(f), "--write"]) == 0
    data = json.loads(f.read_text())
    assert data["toolchain"]["checks"] == [{"name": "test", "run": "pytest -q"}]
    assert data["smoke"]["version"] == {"path": "/version", "sha_field": "sha", "auth_header": "x-dashboard-token"}
    assert data["limits"] == {"max_diff_lines": 300, "max_diff_files": 8, "max_plan_files": 3, "max_context_chars": 60000}
    assert "version_path" not in data["smoke"]
    assert schemas_main(["validate-profile", "--file", str(f), "--write"]) == 0  # idempotent on JSON input
    assert json.loads(f.read_text()) == data


def test_validate_profile_cli_errors(tmp_path, capsys):
    empty = tmp_path / "e.yml"
    empty.write_text("")
    assert schemas_main(["validate-profile", "--file", str(empty)]) == 1
    assert "empty" in capsys.readouterr().err
    bad = tmp_path / "b.yml"
    bad.write_text("toolchain:\n  checks: [{name: a}]\nunknown: 1\n")
    assert schemas_main(["validate-profile", "--file", str(bad), "--write"]) == 1
    err = capsys.readouterr().err
    assert "toolchain.checks.0.run" in err and "unknown" in err
    assert bad.read_text().startswith("toolchain:")  # not rewritten on failure
    assert schemas_main(["validate-profile", "--file", str(tmp_path / "missing.yml")]) == 1


def test_prompt_renders_target_profile(tmp_path, caplog):
    root = tmp_path / "root"
    (root / "agents" / "a").mkdir(parents=True)
    (root / "agents" / "a" / "PROMPT.md").write_text(f"Intro\n\n{PLACEHOLDER}\n\nOutro")
    prof = TargetProfile.model_validate({
        "protected": {"commands": [r"\bdeploy\b"], "env_markers": ["LIVE_MODE"], "paths": ["cfg/*.toml"]},
        "secrets": {"names": ["API_PASSWORD"]},
        "risk": {"high_paths": ["auth/**"], "high_keywords": ["billing"], "priority1_signals": ["data loss"],
                 "never_do": ["rewrite history"]},
        "toolchain": {"checks": [{"name": "lint", "run": "x"}, {"name": "unit", "run": "y"}],
                      "single_test": "pytest {file}"},
        "honeycomb": {"errors": {"group_by": ["error.kind"]}},
        "context_files": ["B.md", "A.md"]})
    text = load_system_prompt("a", "x", root, prof)
    assert PLACEHOLDER not in text and "## Target profile" in text
    for needle in (r"\bdeploy\b", "LIVE_MODE", "cfg/*.toml", "factory.yml", "API_PASSWORD", "auth/**", "billing",
                   "data loss", "rewrite history", "`B.md`, `A.md`", "`lint`, `unit`", "pytest {file}",
                   "at most `3` files per plan", "merge cap `8` non-deleted files / `300` lines", "error.kind"):
        assert needle in text, needle
    assert text.index("Intro") < text.index("## Target profile") < text.index("Outro")
    assert "none configured" in render_target_profile(TargetProfile())

    (root / "agents" / "a" / "PROMPT.md").write_text("No placeholder here")
    with caplog.at_level(logging.WARNING):
        text = load_system_prompt("a", "x", root, TargetProfile())
    assert text.rstrip().split("\n")[0] == "No placeholder here" and "## Target profile" in text
    assert "lacks" in caplog.text


def test_context_order_from_profile(tmp_path):
    ctx = tmp_path / "context"
    ctx.mkdir()
    for n in ("a.md", "b.md", "c.md"):
        (ctx / n).write_text(n)
    msg = build_task_message(tmp_path, "x", "y", profile=TargetProfile.model_validate({"context_files": ["c.md", "a.md"]}))
    assert msg.index('file="c.md"') < msg.index('file="a.md"') < msg.index('file="b.md"')


def test_web_hosts_validation():
    assert TargetProfile().web.allowed_hosts == []
    ok = TargetProfile.model_validate({"web": {"allowed_hosts": ["example.com", "*.example.org", "a-b.example.com"]}})
    assert len(ok.web.allowed_hosts) == 3
    for bad in ("https://example.com", "example.com:443", "example.com/x", "Example.com", "*example.com", "*.com",
                "user@example.com", "", "exa mple.com"):
        with pytest.raises(ValidationError):
            TargetProfile.model_validate({"web": {"allowed_hosts": [bad]}})


def test_prompt_lists_fetch_hosts():
    assert "Web research (`web_search`, `fetch_url`): disabled" in render_target_profile(TargetProfile())
    p = TargetProfile.model_validate({"web": {"allowed_hosts": ["example.com", "*.example.org"]}})
    assert "Web research (`web_search`, `fetch_url`): `example.com`, `*.example.org`" in render_target_profile(p)


def test_web_any_host():
    assert TargetProfile.model_validate({"web": {"allowed_hosts": ["*"]}}).web.allowed_hosts == ["*"]
    with pytest.raises(ValidationError):
        TargetProfile.model_validate({"web": {"allowed_hosts": ["*", "example.com"]}})
    p = TargetProfile.model_validate({"web": {"allowed_hosts": ["*"]}})
    assert "Web research (`web_search`, `fetch_url`): any public https host" in render_target_profile(p)


def test_check_context_cli(tmp_path, capsys):
    root = tmp_path / "repo"
    (root / ".agents").mkdir(parents=True)
    (root / "AGENTS.md").write_text("a" * 40)
    (root / ".agents" / "x.md").write_text("é" * 10)
    (root / "other.txt").write_text("z" * 99999)
    (root / "docs").mkdir()
    (root / "docs" / "CONTRIBUTING.md").write_text("c" * 5000)  # *.md elsewhere is not a context file
    prof = tmp_path / "factory.json"
    prof.write_text(json.dumps({"limits": {"max_context_chars": 1000}}))
    assert schemas_main(["check-context", "--profile", str(prof), "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "AGENTS.md 40" in out and ".agents/x.md 10" in out and "total 50 <= 1000" in out
    assert "other.txt" not in out
    (root / "AGENTS.md").write_text("a" * 1200)
    assert schemas_main(["check-context", "--profile", str(prof), "--root", str(root)]) == 1
    cap = capsys.readouterr()
    assert cap.out == "" and "AGENTS.md 1200" in cap.err and "total 1210 > 1000" in cap.err


def test_network_policy_and_skills_defaults_and_validation():
    p = TargetProfile()
    assert p.network_policy.allowed_hosts == [] and p.network_policy.denied_hosts == []
    assert p.skills.paths == [] and p.skills.max_skills_chars == 24000

    ok = TargetProfile.model_validate({
        "network_policy": {
            "allowed_hosts": ["Registry.NPMjs.org", "*.PyPI.org", "registry.npmjs.org"],
            "denied_hosts": ["Evil.example.com"],
        },
        "skills": {"paths": [".agents/skills/*/SKILL.md"], "max_skills_chars": 12000},
    })
    assert ok.network_policy.allowed_hosts == ["registry.npmjs.org", "*.pypi.org"]
    assert ok.network_policy.denied_hosts == ["evil.example.com"]
    assert ok.skills.paths == [".agents/skills/*/SKILL.md"]
    assert ok.skills.max_skills_chars == 12000

    for bad_host in ("*", "1.2.3.4", "::1", "https://example.com", "example.com:443", "*.com", ""):
        with pytest.raises(ValidationError):
            TargetProfile.model_validate({"network_policy": {"allowed_hosts": [bad_host]}})
        with pytest.raises(ValidationError):
            TargetProfile.model_validate({"network_policy": {"denied_hosts": [bad_host]}})

    for bad_chars in (999, 200001):
        with pytest.raises(ValidationError):
            TargetProfile.model_validate({"skills": {"max_skills_chars": bad_chars}})

    with pytest.raises(ValidationError):
        TargetProfile.model_validate({"network_policy": {"extra": 1}})
    with pytest.raises(ValidationError):
        TargetProfile.model_validate({"skills": {"extra": 1}})


def test_render_target_profile_network_policy():
    default_rendered = render_target_profile(TargetProfile())
    assert "Subprocess network (`shell_in_workspace`, `run_checks`): loopback-only" in default_rendered

    allow_only = TargetProfile.model_validate({"network_policy": {"allowed_hosts": ["registry.npmjs.org"]}})
    allow_rendered = render_target_profile(allow_only)
    assert "allowlist `registry.npmjs.org`" in allow_rendered

    both = TargetProfile.model_validate({
        "network_policy": {"allowed_hosts": ["*.pypi.org"], "denied_hosts": ["evil.example.com"]},
    })
    both_rendered = render_target_profile(both)
    assert "allowlist `*.pypi.org`; denied `evil.example.com`" in both_rendered


def test_check_context_cli_with_skills(tmp_path, capsys):
    root = tmp_path / "repo"
    (root / ".agents" / "skills" / "one").mkdir(parents=True)
    (root / ".agents" / "skills" / "one" / "SKILL.md").write_text("s" * 500)
    (root / ".agents" / "skills" / "one" / "notes.md").write_text("x" * 5000)  # only SKILL.md counts
    (root / "node_modules" / "pkg").mkdir(parents=True)
    (root / "node_modules" / "pkg" / "SKILL.md").write_text("n" * 5000)  # skipped dir
    prof = tmp_path / "factory.json"
    prof.write_text(json.dumps({
        "skills": {"paths": [".agents/skills/*/SKILL.md", "node_modules/*/SKILL.md"], "max_skills_chars": 1000},
    }))
    assert schemas_main(["check-context", "--profile", str(prof), "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "skill .agents/skills/one/SKILL.md 500" in out
    assert "skills total 500 <= 1000" in out

    (root / ".agents" / "skills" / "two").mkdir(parents=True)
    (root / ".agents" / "skills" / "two" / "SKILL.md").write_text("t" * 600)
    prof.write_text(json.dumps({
        "skills": {"paths": [".agents/skills/*/SKILL.md"], "max_skills_chars": 1000},
    }))
    assert schemas_main(["check-context", "--profile", str(prof), "--root", str(root)]) == 1
    cap = capsys.readouterr()
    assert "skills total 1100 > 1000" in cap.err


def test_run_wires_skills_and_network_policy_and_resets_state(tmp_path, monkeypatch):
    from factory import run as run_mod
    from factory.schemas.target_profile import NetworkPolicy
    from factory.tools import net_sandbox, skills as skill_tools

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("WORKSPACE", str(ws))
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    out = tmp_path / "out"
    (inputs / "run.json").write_text(json.dumps({"run_id": "r-wire", "agent": "triage", "phase": "triage"}))
    (inputs / "issue.json").write_text(json.dumps({"number": 1, "title": "t", "body": "b", "labels": []}))
    (inputs / "issues.json").write_text("[]")
    (inputs / "factory.json").write_text(json.dumps({
        "network_policy": {"allowed_hosts": ["registry.npmjs.org", "bad.example.com"]},
        "skills": {"paths": [".agents/skills/*/SKILL.md"], "max_skills_chars": 5000},
    }))
    sk = inputs / "skills" / "custom-hint"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text("---\nslug: custom-hint\ndescription: Target hint\n---\nTarget body\n")

    assert run_mod.tools_for_run("triage", "triage", ["read_file"], set(), False) == ["read_file"]
    assert run_mod.tools_for_run("triage", "triage", ["read_file"], set(), False, has_skills=True) == [
        "read_file", "load_skill",
    ]
    assert run_mod.tools_for_run("triage", "triage", ["read_file", "load_skill"], set(), False, has_skills=True) == [
        "read_file", "load_skill",
    ]

    captured: dict[str, object] = {}
    base_cfg = C.load_config()
    base_cfg["network_policy"] = {"allowed_hosts": [], "denied_hosts": ["bad.example.com"]}
    monkeypatch.setattr(run_mod, "load_config", lambda *a, **k: base_cfg)

    real_build = run_mod._build_model

    def spy_build(spec, fake, cfg=None, deadline_monotonic=None):
        captured["policy"] = net_sandbox.get_network_policy()
        captured["skills"] = skill_tools.skill_names()
        return real_build(spec, True, cfg, deadline_monotonic=deadline_monotonic)

    monkeypatch.setattr(run_mod, "_build_model", spy_build)

    rc = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(inputs), "--out", str(out), "--dry-run", "--fake-model",
    ])
    assert rc == 0
    assert captured["policy"] == NetworkPolicy(
        allowed_hosts=["registry.npmjs.org", "bad.example.com"],
        denied_hosts=["bad.example.com"],
    )
    assert "issue-splitting" in captured["skills"]
    assert "target:custom-hint" in captured["skills"]
    # Process-wide state must be reset in finally
    assert skill_tools.skill_names() == []
    assert net_sandbox.get_network_policy() == NetworkPolicy()
