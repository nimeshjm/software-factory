"""ToolGuard: deny-list for shell commands and path rules for file tools."""

from __future__ import annotations

import ipaddress
import re
import shlex
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry

from factory.config import load_config
from factory.policy.globs import match_glob
from factory.schemas.target_profile import TargetProfile
from factory.tools.workspace import PathEscape, resolve_in_workspace, workspace_root

from .events import GuardLog

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
FETCH_CAP = 20  # fetch_url calls per harness process (one phase)
FETCH_PORT = 443
SEARCH_CAP = 10  # web_search calls per harness process (one phase)
SEARCH_QUERY_MAX = 400
HONEYCOMB_CAP = 8  # honeycomb_query calls per harness process (one phase)
PATH_TOOLS = {"read_file", "list_files", "search_files", "edit_file"}
CURL_VALUE_FLAGS = {"-H", "--header", "-d", "--data", "--data-raw", "--data-binary", "-X", "--request", "-o",
                    "--output", "-u", "--user", "-A", "--user-agent", "-e", "--referer", "-b", "--cookie",
                    "-F", "--form", "-O", "-P", "--post-data", "--header=", "-T"}

# Baseline rules are compiled in; a target profile can only add to them.
# (rule, regex, detail)
BASELINE_SHELL_RULES: tuple[tuple[str, str, str], ...] = (
    ("git_push", r"\bgit\b[^;&|]*\bpush\b", "agents never push; the pipeline does"),
    ("gh_cli", r"(?:^|[\s;&|(`])gh(?:\s|$)", "the GitHub CLI is not available to agents"),
    ("sudo", r"\bsudo\b", "sudo is not allowed"),
)
GIT_HISTORY_DETAIL = (
    "history-rewriting or branch-switching git commands are not allowed; "
    "edit files with edit_file and make forward commits with git_commit"
)
_GIT_HISTORY_SUBCOMMANDS = frozenset({
    "reset", "rebase", "checkout", "switch", "filter-branch", "filter-repo", "update-ref",
})
_GIT_VALUE_FLAGS = frozenset({
    "-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path",
    "--super-prefix", "--attr-source", "--config-env",
})
_ENV_VALUE_FLAGS = frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"})
_SHELL_NAMES = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_GIT_HISTORY_FALLBACK: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bgit\b[^\n;&|]*\b(?:reset|rebase|checkout|switch|filter-branch|filter-repo|update-ref)\b"),
    re.compile(r"\bgit\b[^\n;&|]*\bcommit\b[^\n;&|]*--amend\b"),
    re.compile(r"\bgit\b[^\n;&|]*\bbranch\b[^\n;&|]*(?:\s-[a-zA-Z]*[fDdMmCc]|\s--(?:force|delete|move|copy))\b"),
)
USE_RUN_CHECKS_DETAIL = ("run this through run_checks (it summarises the output); "
                         "for one test use the profile's single_test hint")
# (rule, glob, tools the rule applies to, detail)
ALL_PATH_TOOLS = frozenset(PATH_TOOLS)
BASELINE_PATH_RULES: tuple[tuple[str, str, frozenset[str], str], ...] = (
    ("protected_path", ".git", ALL_PATH_TOOLS, ".git/** is off limits"),
    ("protected_path", ".git/**", ALL_PATH_TOOLS, ".git/** is off limits"),
    ("protected_path", ".github/**", frozenset({"edit_file"}), ".github/** cannot be edited"),
    ("protected_path", "factory.yml", frozenset({"edit_file"}), "factory.yml cannot be edited"),
)
# Env names starting with any of these never reach tool subprocesses, whatever the profile says.
NEVER_EXPORT_PREFIXES: tuple[str, ...] = ("GEMINI", "GITHUB_", "GH_", "OTEL_", "HONEYCOMB", "TAVILY", "FACTORY_",
                                          "ACTIONS_", "RUNNER_")


@dataclass
class Rules:
    """Baseline rules plus the profile's additions, compiled once."""

    shell: list[tuple[str, re.Pattern[str], str]] = field(default_factory=list)
    path_globs: list[str] = field(default_factory=list)

    @classmethod
    def compile(cls, profile: TargetProfile | None = None) -> Rules:
        r = cls([(n, re.compile(rx), d) for n, rx, d in BASELINE_SHELL_RULES])
        if profile is not None:
            for rx in profile.protected.commands:
                r.shell.append(("profile_command", re.compile(rx), f"command matches protected pattern {rx!r}"))
            for m in profile.protected.env_markers:
                r.shell.append(("profile_env_marker", re.compile(rf"(?<![A-Za-z0-9_]){re.escape(m)}(?![A-Za-z0-9_])"),
                                f"{m} must never appear in a command"))
            for chk in profile.toolchain.checks:
                run = chk.run.strip()
                if run:
                    r.shell.append(("use_run_checks", re.compile(rf"^{re.escape(run)}(\s|$)"), USE_RUN_CHECKS_DETAIL))
            r.path_globs = list(profile.protected.paths)
        return r


def _hosts_for(allowed_hosts) -> frozenset[str]:
    if allowed_hosts is None:
        allowed_hosts = load_config().get("allowed_hosts", [])
    return frozenset(h.lower() for h in allowed_hosts) | LOCAL_HOSTS


def _host_matches(host: str, patterns: list[str]) -> bool:
    for p in patterns:
        p = p.lower()
        if p == "*":  # any public host; the private-address and https rules still apply
            return True
        if p.startswith("*."):
            if host.endswith(p[1:]) and len(host) > len(p) - 1:  # subdomains only, never the bare suffix
                return True
        elif host == p:
            return True
    return False


def url_allowed(url: str, allowed_hosts: list[str], *, allow_loopback: bool = False) -> tuple[str, str] | None:
    """Static check of a fetch_url target; return (rule, detail) when it must be refused, else None.

    No DNS here: hosts that resolve to private addresses are the tool's job (it resolves before connecting).
    ``allow_loopback`` is for tests only: it lets loopback hosts use http and any port.
    """
    url = url or ""
    if any(c.isspace() or ord(c) < 32 for c in url):
        return "fetch_url_shape", "url must not contain whitespace or control characters"
    try:
        u = urlparse(url)
        host = (u.hostname or "").lower()
        port = u.port
    except ValueError as e:
        return "fetch_url_shape", f"unparsable url: {e}"
    ip = None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        pass
    loopback = allow_loopback and (host == "localhost" or (ip is not None and ip.is_loopback))
    if u.scheme.lower() != "https" and not (loopback and u.scheme.lower() == "http"):
        return "fetch_scheme", f"only https is allowed, got {u.scheme or '(none)'}"
    if not host:
        return "fetch_url_shape", "url has no host"
    if u.username is not None or u.password is not None or "@" in u.netloc:
        return "fetch_url_shape", "credentials in the url are not allowed"
    if port is not None and port != FETCH_PORT and not loopback:
        return "fetch_url_shape", f"port {port} is not allowed (only {FETCH_PORT})"
    if not allowed_hosts:
        return "fetch_disabled", "no hosts configured in web.allowed_hosts; web research is disabled"
    if ip is not None and not loopback:
        return "fetch_private_address", f"IP literal hosts are not allowed: {host}"
    if not _host_matches(host, allowed_hosts):
        return "fetch_host", f"host not in web.allowed_hosts: {host}"
    return None


def _strip_quotes(cmd: str) -> str:
    return re.sub(r"'[^']*'|\"[^\"]*\"", "''", cmd)


def _tokens(cmd: str) -> list[str]:
    try:
        return shlex.split(cmd, posix=True)
    except ValueError:
        return cmd.split()


def _curl_hosts(cmd: str) -> list[str]:
    hosts: list[str] = []
    toks = _tokens(cmd)
    for i, t in enumerate(toks):
        if t not in ("curl", "wget") and not t.endswith(("/curl", "/wget")):
            continue
        skip = False
        for a in toks[i + 1:]:
            if a in (";", "&&", "||", "|"):
                break
            if skip:
                skip = False
                continue
            if a in CURL_VALUE_FLAGS:
                skip = True
                continue
            if a.startswith("-"):
                continue
            hosts.append((urlparse(a if "://" in a else "//" + a).hostname or "").lower())
        if not hosts:
            hosts.append("")  # curl with no parsable host: treat as non-allowlisted
    return hosts


def _rm_targets(cmd: str) -> list[str] | None:
    """Return path args of rm -r/-f invocations (None if no recursive rm)."""
    toks = _tokens(cmd)
    found: list[str] = []
    hit = False
    for i, t in enumerate(toks):
        if t != "rm" and not t.endswith("/rm"):
            continue
        flags = ""
        for a in toks[i + 1:]:
            if a in (";", "&&", "||", "|"):
                break
            if a.startswith("--"):
                flags += "r" if a == "--recursive" else ""
            elif a.startswith("-"):
                flags += a[1:]
            else:
                found.append(a)
        if "r" in flags.lower():
            hit = True
    return found if hit else None


def _split_segments(cmd: str) -> list[list[str]] | None:
    try:
        lx = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()\n")
        lx.whitespace = " \t\r"
        lx.whitespace_split = True
        toks = [t.lstrip("\n") for t in lx if t]
    except ValueError:
        return None
    segments: list[list[str]] = []
    cur: list[str] = []
    for tok in toks:
        if tok.strip(";&|()\n") == "" or tok in ("{", "}"):
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        segments.append(cur)
    return segments


def _extract_cmd_subs(cmd: str) -> list[str]:
    """Extract `$(...)` and backtick command substitutions outside single-quoted literals."""
    out: list[str] = []
    i = 0
    n = len(cmd)
    in_dq = False
    while i < n:
        ch = cmd[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_dq:
            j = cmd.find("'", i + 1)
            if j == -1:
                break
            i = j + 1
            continue
        if ch == '"':
            in_dq = not in_dq
            i += 1
            continue
        if ch == "`":
            j = i + 1
            while j < n and cmd[j] != "`":
                if cmd[j] == "\\" and j + 1 < n:
                    j += 2
                else:
                    j += 1
            if j < n:
                out.append(cmd[i + 1:j])
                i = j + 1
                continue
        if ch == "$" and i + 1 < n and cmd[i + 1] == "(":
            depth = 1
            j = i + 2
            sub_dq = False
            while j < n and depth > 0:
                c2 = cmd[j]
                if c2 == "\\" and j + 1 < n:
                    j += 2
                    continue
                if c2 == "'" and not sub_dq:
                    k = cmd.find("'", j + 1)
                    if k == -1:
                        break
                    j = k + 1
                    continue
                if c2 == '"':
                    sub_dq = not sub_dq
                elif not sub_dq:
                    if c2 == "(":
                        depth += 1
                    elif c2 == ")":
                        depth -= 1
                j += 1
            if depth == 0:
                out.append(cmd[i + 2:j - 1])
                i = j
                continue
        i += 1
    return out


def _strip_cmd_wrappers(seg: list[str]) -> tuple[list[str], list[str]]:
    """Strip env vars and prefix wrappers; return (remaining_tokens, extra_env_split_strings)."""
    extra_cmds: list[str] = []
    i = 0
    while i < len(seg):
        tok = seg[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            i += 1
        elif tok in ("!", "command", "builtin", "exec", "time", "nohup"):
            i += 1
        elif tok == "env" or tok.endswith("/env"):
            i += 1
            while i < len(seg):
                a = seg[i]
                if a == "--":
                    i += 1
                    break
                if a in _ENV_VALUE_FLAGS:
                    if a in ("-S", "--split-string") and i + 1 < len(seg):
                        extra_cmds.append(seg[i + 1])
                    i += 2
                elif a.startswith("--split-string="):
                    extra_cmds.append(a.split("=", 1)[1])
                    i += 1
                elif a.startswith("-S") and len(a) > 2:
                    extra_cmds.append(a[2:])
                    i += 1
                elif a.startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", a):
                    i += 1
                else:
                    break
        else:
            break
    return seg[i:], extra_cmds


def _git_subcommand_and_args(args: list[str]) -> tuple[str | None, list[str]]:
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            i += 1
            continue
        if tok in _GIT_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok, args[i + 1:]
    return None, []


def _check_git_history(cmd: str, depth: int = 0) -> tuple[str, str] | None:
    if depth > 4:
        return None
    for sub_cmd in _extract_cmd_subs(cmd):
        hit = _check_git_history(sub_cmd, depth + 1)
        if hit:
            return hit
    segments = _split_segments(cmd)
    if segments is None:
        for rx in _GIT_HISTORY_FALLBACK:
            if rx.search(cmd):
                return "git_history", GIT_HISTORY_DETAIL
        return None
    for raw_seg in segments:
        seg, extra_cmds = _strip_cmd_wrappers(raw_seg)
        for extra in extra_cmds:
            hit = _check_git_history(extra, depth + 1)
            if hit:
                return hit
        if not seg:
            continue
        head = seg[0].rsplit("/", 1)[-1]
        if head == "eval" and len(seg) > 1:
            hit = _check_git_history(" ".join(seg[1:]), depth + 1)
            if hit:
                return hit
            continue
        if head in _SHELL_NAMES:
            for idx, arg in enumerate(seg[1:], 1):
                if arg == "-c" or (arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]):
                    if idx + 1 < len(seg):
                        hit = _check_git_history(seg[idx + 1], depth + 1)
                        if hit:
                            return hit
                    break
            continue
        if head != "git":
            continue
        sub, rest = _git_subcommand_and_args(seg[1:])
        if sub in _GIT_HISTORY_SUBCOMMANDS:
            return "git_history", GIT_HISTORY_DETAIL
        if sub == "commit" and any(a == "--amend" or a.startswith("--amend=") for a in rest):
            return "git_history", GIT_HISTORY_DETAIL
        if sub == "branch":
            for a in rest:
                if a == "--":
                    break
                if a in ("--force", "--delete", "--move", "--copy"):
                    return "git_history", GIT_HISTORY_DETAIL
                if a.startswith("-") and not a.startswith("--") and any(ch in "fDdMmCc" for ch in a[1:]):
                    return "git_history", GIT_HISTORY_DETAIL
    return None


def check_shell(command: str, workspace: Path | None = None, allowed_hosts=None,
                profile: TargetProfile | None = None, rules: Rules | None = None) -> tuple[str, str] | None:
    """Return (rule, detail) when the command must be blocked, else None."""
    c = command or ""
    rules = rules or Rules.compile(profile)
    for name, rx, detail in rules.shell:
        if name.startswith("profile_") or name == "use_run_checks":
            continue
        if rx.search(c):
            return name, detail
    git_hit = _check_git_history(c)
    if git_hit:
        return git_hit
    if re.search(r"\b(?:curl|wget)\b", c):
        allowed = _hosts_for(allowed_hosts)
        bad = [h for h in _curl_hosts(c) if h not in allowed]
        if bad:
            return "network_host", f"host not in allowlist: {bad[0] or '(unparsed)'}"
    rm = _rm_targets(c)
    if rm is not None:
        ws = (workspace or workspace_root()).resolve()
        for target in rm:
            if "$" in target or "`" in target or target.startswith("~"):
                return "rm_rf_outside_workspace", f"unresolvable rm target: {target}"
            p = Path(target)
            p = p if p.is_absolute() else ws / p
            try:
                p.resolve().relative_to(ws)
            except ValueError:
                return "rm_rf_outside_workspace", f"rm -r target outside workspace: {target}"
    if re.search(r"\b(?:nohup|setsid|disown)\b", c):
        return "background", "background processes are not allowed"
    if re.search(r"(?<![&>|])&(?![&>])", _strip_quotes(c)):
        return "background", "background '&' is not allowed"
    if re.search(r"(?:>|\btee\b|\bsed\s+-i|\bmv\b|\bcp\b|\brm\b)[^;&|]*\.(?:github|git)(?![\w.-])", c):
        return "protected_path_write", "writes to .github/ or .git/ are not allowed"
    for name, rx, detail in rules.shell:
        if name.startswith("profile_") and rx.search(c):
            return name, detail
    stripped = c.strip()  # last, so a protected-command match wins over use_run_checks
    for name, rx, detail in rules.shell:
        if name == "use_run_checks" and rx.search(stripped):
            return name, detail
    return None


def _norm_rel(p: Path, root: Path) -> str:
    return p.relative_to(root).as_posix()


def check_path_tool(name: str, tool_input: dict, workspace: Path | None = None,
                    profile: TargetProfile | None = None, rules: Rules | None = None) -> tuple[str, str] | None:
    """Return (rule, detail) when a path tool call must be blocked, else None."""
    rules = rules or Rules.compile(profile)
    ws = (workspace or workspace_root()).resolve()
    paths: list[str] = []
    if name in ("read_file", "list_files", "edit_file"):
        paths.append(str(tool_input.get("path", "." if name == "list_files" else "")))
    elif name == "search_files":
        g = str(tool_input.get("path_glob", "**/*"))
        if ".." in Path(g).parts or Path(g).is_absolute():
            return "path_outside_workspace", f"path_glob must be relative without '..': {g}"
        paths.append(".")
    resolved: Path | None = None
    for raw in paths:
        try:
            resolved = resolve_in_workspace(raw, ws)
        except PathEscape as e:
            return "path_outside_workspace", str(e)
    if resolved is None:
        return None
    rel = _norm_rel(resolved, ws) if resolved != ws else "."
    for rule, glob, tools, detail in BASELINE_PATH_RULES:
        if name in tools and match_glob(rel, glob):
            return rule, f"{detail}: {rel}"
    if name == "edit_file":
        for glob in rules.path_globs:
            if match_glob(rel, glob):
                return "profile_path", f"{rel} is protected by the target profile ({glob})"
    return None


def evaluate(name: str, tool_input: dict, workspace: Path | None = None, allowed_hosts=None,
             profile: TargetProfile | None = None, rules: Rules | None = None) -> tuple[str, str] | None:
    rules = rules or Rules.compile(profile)
    if name == "shell_in_workspace":
        return check_shell(str(tool_input.get("command", "")), workspace, allowed_hosts, rules=rules)
    if name in PATH_TOOLS:
        return check_path_tool(name, tool_input, workspace, rules=rules)
    if name == "fetch_url":
        hosts = list(profile.web.allowed_hosts) if profile is not None else []
        return url_allowed(str(tool_input.get("url", "")), hosts)
    if name == "web_search":
        q = str(tool_input.get("query", "")).strip()
        if not 1 <= len(q) <= SEARCH_QUERY_MAX:
            return "search_query", f"query must be 1..{SEARCH_QUERY_MAX} characters"
    return None


class ToolGuard(HookProvider):
    def __init__(self, log: GuardLog, profile: TargetProfile | None = None, allowed_hosts=None) -> None:
        self.log = log
        self.profile = profile or TargetProfile()
        self.rules = Rules.compile(self.profile)
        self.allowed_hosts = _hosts_for(allowed_hosts)
        self.fetches = 0
        self.searches = 0
        self.honeycomb_queries = 0
        self._finalize_allowed_tools: frozenset[str] | None = None

    def set_finalize_tools(self, allowed: Iterable[str] | None) -> None:
        """Restrict tool calls to ``allowed`` during finalize mode, or pass None to restore normal rules."""
        self._finalize_allowed_tools = frozenset(allowed) if allowed is not None else None

    def register_hooks(self, registry: HookRegistry, **kwargs) -> None:  # noqa: ANN003
        registry.add_callback(BeforeToolCallEvent, self.before_tool)

    def before_tool(self, event: BeforeToolCallEvent) -> None:
        name = event.tool_use.get("name", "")
        if self._finalize_allowed_tools is not None and name not in self._finalize_allowed_tools:
            allowed_str = ", ".join(sorted(self._finalize_allowed_tools))
            detail = f"phase budget is spent; only {allowed_str} allowed during finalize"
            event.cancel_tool = f"[tool_guard] Blocked finalize_only: {detail}"
            self.log.record("tool_guard", "finalize_only", f"{name}: {detail}")
            return
        verdict = evaluate(name, event.tool_use.get("input") or {}, allowed_hosts=self.allowed_hosts,
                           profile=self.profile, rules=self.rules)
        if name == "fetch_url":
            self.fetches += 1
            if self.fetches > FETCH_CAP:
                verdict = ("fetch_cap", f"at most {FETCH_CAP} fetch_url calls per phase")
        if name == "web_search":
            self.searches += 1
            if self.searches > SEARCH_CAP:
                verdict = ("search_cap", f"at most {SEARCH_CAP} web_search calls per phase")
        if name == "honeycomb_query":
            self.honeycomb_queries += 1
            if self.honeycomb_queries > HONEYCOMB_CAP:
                verdict = ("honeycomb_cap", f"at most {HONEYCOMB_CAP} honeycomb_query calls per phase")
        if verdict:
            rule, detail = verdict
            event.cancel_tool = f"[tool_guard] Blocked {rule}: {detail}"
            self.log.record("tool_guard", rule, f"{name}: {detail}")
