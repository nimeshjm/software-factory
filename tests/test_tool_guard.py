import os
from types import SimpleNamespace

import pytest

from factory.guards import GuardLog, ToolGuard
from factory.guards.tool_guard import (BASELINE_PATH_RULES, BASELINE_SHELL_RULES, NEVER_EXPORT_PREFIXES, check_shell,
                                       evaluate)
from factory.schemas.target_profile import TargetProfile
from factory.tools import shell
from factory.tools.workspace import clean_env

HOSTS = {"api.github.com"}


@pytest.mark.parametrize("cmd,rule", [
    ("git push origin main", "git_push"),
    ("git -C . push", "git_push"),
    ("gh pr create", "gh_cli"),
    ("echo hi && gh issue list", "gh_cli"),
    ("curl https://evil.example.com/x", "network_host"),
    ("wget evil.example.com/a", "network_host"),
    ("rm -rf /", "rm_rf_outside_workspace"),
    ("rm -rf ~/stuff", "rm_rf_outside_workspace"),
    ("rm -rf $HOME", "rm_rf_outside_workspace"),
    ("rm -fr ../other", "rm_rf_outside_workspace"),
    ("sudo ls", "sudo"),
    ("sleep 100 &", "background"),
    ("nohup make serve", "background"),
    ("echo x > .github/workflows/a.yml", "protected_path_write"),
    ("git reset --hard 0bc3ef5", "git_history"),
    ("git -C . reset --soft HEAD~1", "git_history"),
    ("git --no-pager reset HEAD", "git_history"),
    ("git rebase main", "git_history"),
    ("git checkout main", "git_history"),
    ("git switch -c x", "git_history"),
    ("git commit --amend --no-edit", "git_history"),
    ("git branch -f feat/1 main", "git_history"),
    ("git branch -D feat/1", "git_history"),
    ("git branch --delete feat/1", "git_history"),
    ("git status && git reset --hard", "git_history"),
    ("git --git-dir .git reset --hard", "git_history"),
    ("git --git-dir=.git reset --hard", "git_history"),
    ("git --work-tree . checkout -- .", "git_history"),
    ("git -C. reset --hard", "git_history"),
    ("git -c user.name=x reset --hard", "git_history"),
    ('git "reset" --hard', "git_history"),
    ('git re""set --hard', "git_history"),
    ('sh -c "git reset --hard"', "git_history"),
    ("bash -c 'git checkout main'", "git_history"),
    ('eval "git rebase main"', "git_history"),
    ("env -i PATH=/usr/bin git reset --hard", "git_history"),
    ('env -S "git reset --hard"', "git_history"),
    ('env --split-string="git checkout main"', "git_history"),
    ("(git reset --hard)", "git_history"),
    ("{ git reset --hard; }", "git_history"),
    ("! git reset --hard", "git_history"),
    ("exec git reset --hard", "git_history"),
    ("time git reset --hard", "git_history"),
    ("echo $(git reset --hard)", "git_history"),
    ('echo "$(git reset --hard)"', "git_history"),
    ("echo `git reset --hard`", "git_history"),
    ("git status;git reset --hard", "git_history"),
    ("git filter-repo --path x", "git_history"),
    ("git update-ref HEAD main", "git_history"),
])
def test_shell_blocked(ws, cmd, rule):
    got = check_shell(cmd, ws, HOSTS)
    assert got and got[0] == rule, got


@pytest.mark.parametrize("cmd", [
    "make test", "pytest -q", "git status", "git diff", "ls -la src",
    "rm -rf build", "rm -rf dist/out", "curl -s http://localhost:8787/health",
    "curl -H 'x: y' https://api.github.com/repos/o/r", "pytest 2>&1 | tail -5",
    "grep -r 'a&b' src", "cat .gitignore", "cp a.txt .gitignore",
    # generic baseline no longer carries target-specific rules
    "npx wrangler deploy", "EVAL_LIVE=1 npm test", "npm run deploy",
    'git log --grep="reset"', "git show main:src/reset.ts", "git diff -- src/checkout.ts",
    "git branch --show-current", "git branch -a", "git revert --no-edit HEAD",
    'echo "git reset --hard"', "echo '$(git reset --hard)'", "git branch\nls -d dir",
])
def test_shell_allowed(ws, cmd):
    assert check_shell(cmd, ws, HOSTS) is None, cmd


def test_registry_host_not_in_baseline(ws):
    assert check_shell("curl https://registry.npmjs.org/x", ws, HOSTS)[0] == "network_host"
    assert check_shell("curl https://registry.npmjs.org/x", ws, HOSTS | {"registry.npmjs.org"}) is None


def test_allowed_hosts_default_from_factory_config(ws):
    assert check_shell("curl -s https://api.github.com/x", ws) is None
    assert check_shell("curl -s https://evil.example.com/x", ws)[0] == "network_host"


def test_path_outside_and_dotdot(ws):
    assert evaluate("read_file", {"path": "../x"})[0] == "path_outside_workspace"
    assert evaluate("read_file", {"path": "/etc/passwd"})[0] == "path_outside_workspace"
    assert evaluate("search_files", {"pattern": "x", "path_glob": "../**"})[0] == "path_outside_workspace"


def test_symlink_escape(ws, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("s")
    (ws / "link").symlink_to(outside)
    assert evaluate("read_file", {"path": "link"})[0] == "path_outside_workspace"


def test_protected_paths(ws):
    (ws / ".github").mkdir()
    assert evaluate("edit_file", {"path": ".github/workflows/ci.yml", "command": "create", "file_text": "x"})[0] == "protected_path"
    assert evaluate("edit_file", {"path": "factory.yml", "command": "create", "file_text": "x"})[0] == "protected_path"
    assert evaluate("read_file", {"path": ".git/config"})[0] == "protected_path"
    assert evaluate("read_file", {"path": ".github/workflows/ci.yml"}) is None
    assert evaluate("read_file", {"path": "factory.yml"}) is None


def test_allow_path(ws):
    (ws / "src").mkdir()
    assert evaluate("edit_file", {"path": "src/a.py", "command": "create", "file_text": "x"}) is None
    assert evaluate("list_files", {"path": "."}) is None
    assert evaluate("unknown_tool", {}) is None


def test_hook_sets_cancel_and_logs(ws):
    log = GuardLog()
    ev = SimpleNamespace(tool_use={"name": "shell_in_workspace", "input": {"command": "git push"}}, cancel_tool=False)
    ToolGuard(log, allowed_hosts=HOSTS).before_tool(ev)
    assert ev.cancel_tool.startswith("[tool_guard] Blocked git_push:")
    assert log.events[0]["guard"] == "tool_guard" and log.events[0]["rule"] == "git_push"
    ok = SimpleNamespace(tool_use={"name": "shell_in_workspace", "input": {"command": "make test"}}, cancel_tool=False)
    ToolGuard(log, allowed_hosts=HOSTS).before_tool(ok)
    assert ok.cancel_tool is False


def _hook(guard, name, **inp):
    ev = SimpleNamespace(tool_use={"name": name, "input": inp}, cancel_tool=False)
    guard.before_tool(ev)
    return ev.cancel_tool


def test_profile_rules_block_and_default_allows(ws):
    prof = TargetProfile.model_validate({"protected": {"commands": [r"\bwrangler\b"], "env_markers": ["EVAL_LIVE"],
                                                       "paths": ["config/prod.*"]}})
    strict, lax = ToolGuard(GuardLog(), prof, HOSTS), ToolGuard(GuardLog(), TargetProfile(), HOSTS)
    for cmd in ("npx wrangler deploy", "node_modules/.bin/wrangler dev"):
        assert _hook(strict, "shell_in_workspace", command=cmd).startswith("[tool_guard] Blocked profile_command:")
        assert _hook(lax, "shell_in_workspace", command=cmd) is False
    assert _hook(strict, "shell_in_workspace", command="EVAL_LIVE=1 npm test").startswith(
        "[tool_guard] Blocked profile_env_marker:")
    assert _hook(lax, "shell_in_workspace", command="EVAL_LIVE=1 npm test") is False
    assert _hook(strict, "shell_in_workspace", command="EVAL_LIVE_OTHER=1 make") is False  # whole-name match
    (ws / "config").mkdir()
    assert _hook(strict, "edit_file", path="config/prod.json", command="create", file_text="x").startswith(
        "[tool_guard] Blocked profile_path:")
    assert _hook(strict, "read_file", path="config/prod.json") is False
    assert _hook(lax, "edit_file", path="config/prod.json", command="create", file_text="x") is False


def _checks_profile(**extra):
    return TargetProfile.model_validate({"toolchain": {"checks": [
        {"name": "typecheck", "run": "npm run typecheck"}, {"name": "lint", "run": "npm run lint"},
        {"name": "test", "run": "npm test"}]}, **extra})


@pytest.mark.parametrize("cmd,blocked", [
    ("npm test", True), ("  npm test  ", True), ("npm test -- --run", True), ("npm run typecheck", True),
    ("npm run lint", True), ("npm tests", False), ("npx vitest run test/api.test.ts", False),
    ("git diff --stat", False),
])
def test_use_run_checks(ws, cmd, blocked):
    got = check_shell(cmd, ws, HOSTS, profile=_checks_profile())
    assert (got is not None) == blocked
    if blocked:
        assert got[0] == "use_run_checks"
        assert got[1] == ("run this through run_checks (it summarises the output); "
                          "for one test use the profile's single_test hint")
        assert evaluate("shell_in_workspace", {"command": cmd}, ws, HOSTS, profile=_checks_profile()) == got
        assert _hook(ToolGuard(GuardLog(), _checks_profile(), HOSTS), "shell_in_workspace", command=cmd).startswith(
            "[tool_guard] Blocked use_run_checks: run this through run_checks")


def test_use_run_checks_needs_checks_and_only_shell(ws):
    assert check_shell("npm test", ws, HOSTS, profile=TargetProfile()) is None
    g = ToolGuard(GuardLog(), TargetProfile(), HOSTS)
    assert _hook(g, "shell_in_workspace", command="npm test") is False


def test_use_run_checks_protected_command_wins(ws):
    prof = _checks_profile(protected={"commands": [r"\bnpm\b"]})
    assert check_shell("npm test", ws, HOSTS, profile=prof)[0] == "profile_command"
    assert check_shell("git push && npm test", ws, HOSTS, profile=prof)[0] == "git_push"
    assert _hook(ToolGuard(GuardLog(), _checks_profile(), HOSTS), "read_file", path="npm test") is False


def test_profile_cannot_remove_baseline(ws):
    prof = TargetProfile.model_validate({"protected": {"commands": ["x"]}, "toolchain": {"env_prefixes": ["GH_"]}})
    g = ToolGuard(GuardLog(), prof, HOSTS)
    assert _hook(g, "shell_in_workspace", command="git push").startswith("[tool_guard] Blocked git_push")
    assert _hook(g, "shell_in_workspace", command="git reset --hard HEAD~1").startswith("[tool_guard] Blocked git_history")
    assert _hook(g, "shell_in_workspace", command="gh pr list").startswith("[tool_guard] Blocked gh_cli")
    assert _hook(g, "edit_file", path="factory.yml", command="create", file_text="x").startswith(
        "[tool_guard] Blocked protected_path")
    assert {r for r, *_ in BASELINE_SHELL_RULES} >= {"git_push", "gh_cli", "sudo"}
    assert {g_ for _, g_, *_ in BASELINE_PATH_RULES} >= {".git/**", ".github/**", "factory.yml"}


def test_clean_env_never_exports(monkeypatch, set_prof):
    for k in ("GEMINI_API_KEY", "OTEL_EXPORTER_X", "GITHUB_TOKEN", "FACTORY_RUN_ID", "HONEYCOMB_QUERY_KEY",
              "APP_MODE", "NODE_ENV"):
        monkeypatch.setenv(k, "v")
    base = clean_env()
    assert "APP_MODE" not in base and "NODE_ENV" not in base and "PATH" in base and base["CI"]
    set_prof(toolchain={"env_prefixes": ["GEMINI", "OTEL_", "GITHUB_", "NODE_", "APP_"]})
    env = clean_env()
    assert env["NODE_ENV"] == "v" and env["APP_MODE"] == "v"
    assert not [k for k in env if k.startswith(NEVER_EXPORT_PREFIXES)]
    assert "GEMINI_API_KEY" in os.environ


def test_shell_tool_cannot_see_never_export(ws, monkeypatch, set_prof):
    monkeypatch.setenv("GEMINI_API_KEY", "topsecret")
    monkeypatch.setenv("OTEL_X", "otelsecret")
    set_prof(toolchain={"env_prefixes": ["GEMINI", "OTEL_"]})
    out = shell.shell_in_workspace("echo [$GEMINI_API_KEY][$OTEL_X]")
    assert "topsecret" not in out and "otelsecret" not in out and "[][]" in out


# --- fetch_url -------------------------------------------------------------
from factory.guards.tool_guard import url_allowed  # noqa: E402

FH = ["example.com", "*.example.org"]


@pytest.mark.parametrize("url", [
    "https://example.com/a?b=1", "https://example.com:443/x", "https://EXAMPLE.com/",
    "https://api.example.org/x", "https://a.b.example.org/",
])
def test_url_allowed_ok(url):
    assert url_allowed(url, FH) is None


@pytest.mark.parametrize("url,rule", [
    ("http://example.com/", "fetch_scheme"),
    ("ftp://example.com/", "fetch_scheme"),
    ("example.com/x", "fetch_scheme"),
    ("https://example.com:8443/", "fetch_url_shape"),
    ("https://user:pw@example.com/", "fetch_url_shape"),
    ("https://user@example.com/", "fetch_url_shape"),
    ("https://example.com/a b", "fetch_url_shape"),
    ("https://example.org/", "fetch_host"),  # wildcard never matches the bare suffix
    ("https://notexample.org/", "fetch_host"),
    ("https://evil.com/", "fetch_host"),
    ("https://example.com.evil.com/", "fetch_host"),
    ("https://93.184.216.34/", "fetch_private_address"),
    ("https://127.0.0.1/", "fetch_private_address"),
    ("https://169.254.169.254/latest/meta-data", "fetch_private_address"),
    ("https://10.0.0.5/", "fetch_private_address"),
    ("https://[::1]/", "fetch_private_address"),
])
def test_url_denied(url, rule):
    got = url_allowed(url, FH)
    assert got and got[0] == rule, got


def test_url_empty_list_is_disabled():
    assert url_allowed("https://example.com/", [])[0] == "fetch_disabled"
    assert url_allowed("https://169.254.169.254/", [])[0] == "fetch_disabled"


def test_url_allow_loopback_is_narrow():
    assert url_allowed("http://127.0.0.1:8000/", ["127.0.0.1"], allow_loopback=True) is None
    assert url_allowed("http://127.0.0.1:8000/", ["127.0.0.1"])[0] == "fetch_scheme"
    assert url_allowed("http://example.com:8000/", ["example.com"], allow_loopback=True)[0] == "fetch_scheme"
    assert url_allowed("https://10.0.0.5/", ["10.0.0.5"], allow_loopback=True)[0] == "fetch_private_address"


def test_fetch_guard_hook_and_cap(ws):
    prof = TargetProfile.model_validate({"web": {"allowed_hosts": ["example.com"]}})
    log = GuardLog()
    g = ToolGuard(log, prof, HOSTS)
    assert _hook(g, "fetch_url", url="https://evil.com/").startswith("[tool_guard] Blocked fetch_host:")
    assert log.events[-1]["rule"] == "fetch_host"
    g = ToolGuard(GuardLog(), prof, HOSTS)
    for _ in range(20):
        assert _hook(g, "fetch_url", url="https://example.com/") is False
    assert _hook(g, "fetch_url", url="https://example.com/").startswith("[tool_guard] Blocked fetch_cap:")
    # a fresh guard (new phase) starts at zero; no profile hosts means disabled
    assert _hook(ToolGuard(GuardLog(), None, HOSTS), "fetch_url", url="https://example.com/").startswith(
        "[tool_guard] Blocked fetch_disabled:")
    # fetch_url does not inherit the shell host allowlist or its localhost entries
    assert _hook(ToolGuard(GuardLog(), prof, HOSTS), "fetch_url", url="https://api.github.com/").startswith(
        "[tool_guard] Blocked fetch_host:")


def test_web_search_guard_query_and_cap(ws):
    log = GuardLog()
    g = ToolGuard(log, None, HOSTS)
    for q in ("", "   ", "x" * 401):
        assert _hook(g, "web_search", query=q).startswith("[tool_guard] Blocked search_query:")
    assert log.events[-1]["rule"] == "search_query"
    g = ToolGuard(GuardLog(), None, HOSTS)
    for _ in range(10):
        assert _hook(g, "web_search", query="  python httpx  ") is False
    assert _hook(g, "web_search", query="python httpx").startswith("[tool_guard] Blocked search_cap:")
    assert _hook(ToolGuard(GuardLog(), None, HOSTS), "web_search", query="x" * 400) is False


def test_tavily_key_never_exported(ws, monkeypatch, set_prof):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-secretsecret")
    set_prof(toolchain={"env_prefixes": ["TAVILY"]})
    assert "TAVILY_API_KEY" not in clean_env()
    assert "tvly-secretsecret" not in shell.shell_in_workspace("echo [$TAVILY_API_KEY]")


def test_url_allowed_any_host_keeps_baseline():
    assert url_allowed("https://anything.example.net/x", ["*"]) is None
    assert url_allowed("http://anything.example.net/", ["*"])[0] == "fetch_scheme"
    assert url_allowed("https://anything.example.net:8443/", ["*"])[0] == "fetch_url_shape"
    assert url_allowed("https://10.0.0.5/", ["*"])[0] == "fetch_private_address"
    assert url_allowed("https://169.254.169.254/", ["*"])[0] == "fetch_private_address"


def test_honeycomb_guard_cap(ws):
    log = GuardLog()
    g = ToolGuard(log, None, HOSTS)
    for _ in range(8):
        assert _hook(g, "honeycomb_query", query_json="{}") is False
    blocked = _hook(g, "honeycomb_query", query_json="{}")
    assert blocked.startswith("[tool_guard] Blocked honeycomb_cap:")
    assert log.events[-1]["guard"] == "tool_guard" and log.events[-1]["rule"] == "honeycomb_cap"


def test_finalize_only_plan_artifact_and_restore(ws):
    log = GuardLog()
    g = ToolGuard(log, None, HOSTS)
    g.set_finalize_tools({"PlanArtifact"})

    for name, inp in (
        ("read_file", {"path": "src/a.py"}),
        ("search_files", {"pattern": "foo"}),
        ("list_files", {"path": "."}),
    ):
        blocked = _hook(g, name, **inp)
        assert blocked.startswith("[tool_guard] Blocked finalize_only:"), (name, blocked)
        assert "PlanArtifact" in blocked
        assert log.events[-1]["guard"] == "tool_guard"
        assert log.events[-1]["rule"] == "finalize_only"
        assert log.events[-1]["detail"].startswith(f"{name}: ")

    assert _hook(g, "PlanArtifact", plan_md="ok") is False

    g.set_finalize_tools(None)
    assert _hook(g, "read_file", path="src/a.py") is False
    assert _hook(g, "search_files", pattern="foo") is False
    assert _hook(g, "list_files", path=".") is False


def test_finalize_only_build_proposal_and_git_commit(ws):
    log = GuardLog()
    g = ToolGuard(log, None, HOSTS)
    g.set_finalize_tools({"BuildProposal", "git_commit"})

    assert _hook(g, "git_commit", message="wip") is False
    assert _hook(g, "BuildProposal", branch="feat/1-x") is False

    for name, inp in (
        ("edit_file", {"path": "src/a.py", "command": "create", "file_text": "x"}),
        ("run_checks", {}),
    ):
        blocked = _hook(g, name, **inp)
        assert blocked.startswith("[tool_guard] Blocked finalize_only:"), (name, blocked)
        assert "BuildProposal, git_commit" in blocked
        assert log.events[-1]["guard"] == "tool_guard"
        assert log.events[-1]["rule"] == "finalize_only"

