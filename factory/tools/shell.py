"""Shell, checks and git tools running inside WORKSPACE with a reduced environment."""

from __future__ import annotations

import hashlib
import os
import subprocess

from strands import tool

from . import net_sandbox
from .net_sandbox import SandboxUnavailableError
from .profile import get_profile
from .workspace import clean_env, workspace_root

MAX_OUT = 20_000
TRAILER = "Co-Authored-By: software-factory <factory@users.noreply.github.com>"
_PASS_CACHE: dict[tuple[str, tuple[tuple[str, str], ...], str], tuple[str, str]] = {}


def clear_checks_cache() -> None:
    """Clear the cached passing run_checks results."""
    _PASS_CACHE.clear()


def _run_bytes(args: list[str], timeout: float = 30) -> tuple[int, bytes]:
    try:
        proc = subprocess.run(
            args,
            cwd=workspace_root(),
            env=clean_env(),
            capture_output=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return 124, b""
    return proc.returncode, proc.stdout or b""


def _git_is_dirty() -> bool:
    code, out = _run_bytes(["git", "status", "--porcelain"])
    return code == 0 and bool(out.strip())


def _hash_part(h: "hashlib._Hash", tag: bytes, data: bytes) -> None:
    h.update(tag)
    h.update(f":{len(data)}:".encode("ascii"))
    h.update(data)


def _workspace_fingerprint() -> str | None:
    code, out = _run_bytes(["git", "rev-parse", "--is-inside-work-tree"])
    if code != 0 or out.strip() != b"true":
        return None
    h = hashlib.sha256()
    head_code, head_out = _run_bytes(["git", "rev-parse", "HEAD"])
    _hash_part(h, b"HEAD", head_out if head_code == 0 else b"UNBORN")
    for tag, cmd in (
        (b"STATUS", ["git", "status", "--porcelain", "-z"]),
        (b"DIFF", ["git", "diff", "--no-ext-diff", "--no-textconv", "--binary"]),
        (b"CACHED", ["git", "diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary"]),
    ):
        rc, part_out = _run_bytes(cmd)
        if rc != 0:
            return None
        _hash_part(h, tag, part_out)
    rc, untracked_out = _run_bytes(["git", "ls-files", "--others", "--exclude-standard", "-z"])
    if rc != 0:
        return None
    ws = workspace_root()
    paths = sorted(p.decode("utf-8", "surrogateescape") for p in untracked_out.split(b"\x00") if p)
    for rel in paths:
        path_bytes = rel.encode("utf-8", "surrogateescape")
        p = ws / rel
        if p.is_symlink():
            _hash_part(h, b"LNK:" + path_bytes, os.readlink(p).encode("utf-8", "surrogateescape"))
        elif p.is_dir():
            _hash_part(h, b"DIR:" + path_bytes, b"<dir>")
        elif p.is_file():
            try:
                with p.open("rb") as f:
                    st = os.fstat(f.fileno())
                    h.update(b"FILE:")
                    h.update(f"{len(path_bytes)}:{st.st_size}:".encode("ascii"))
                    h.update(path_bytes)
                    while chunk := f.read(65536):
                        h.update(chunk)
            except OSError:
                _hash_part(h, b"MISS:" + path_bytes, b"<missing>")
        else:
            _hash_part(h, b"MISS:" + path_bytes, b"<missing>")
    return h.hexdigest()


def _run(args: list[str] | str, *, shell: bool, timeout: float) -> tuple[int, str]:
    cwd = workspace_root()
    cmd: list[str] = ["sh", "-c", args] if shell else args  # type: ignore[assignment]
    try:
        proc = net_sandbox.run_sandboxed(
            cmd,
            cwd=cwd,
            env=clean_env(),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"")
        out = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
        return 124, f"{out}\n[timed out after {timeout}s]"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _tail(text: str, lines: int) -> str:
    parts = text.splitlines()
    return "\n".join(parts[-lines:])


def _clip(text: str) -> str:
    if len(text) <= MAX_OUT:
        return text
    h = MAX_OUT // 2
    return text[:h] + f"\n[... {len(text) - MAX_OUT} chars omitted ...]\n" + text[-h:]


@tool
def shell_in_workspace(command: str, timeout: int = 120) -> str:
    """Run a shell command (sh -c) in the workspace. Pushes, background jobs and off-allowlist network access are blocked.

    Args:
        command: The command line to run.
        timeout: Timeout in seconds (default 120).
    """
    timeout = max(1, min(int(timeout), 600))
    try:
        code, out = _run(command, shell=True, timeout=timeout)
    except SandboxUnavailableError as exc:
        return f"error: blocked net_sandbox: {exc}"
    return f"exit_code={code}\n{_clip(out)}"


@tool
def run_checks() -> str:
    """Run the target's configured checks (as defined in its factory.yml) in order and summarise the result."""
    profile = get_profile()
    steps = [(c.name, c.run) for c in profile.toolchain.checks]
    if not steps:
        return "run_checks: no checks configured in factory.yml"
    fmt = (profile.toolchain.format or "").strip()
    ws_key = str(workspace_root().resolve())
    cache_key = (ws_key, tuple(steps), fmt)
    fp = _workspace_fingerprint()
    if fp is not None and (cached := _PASS_CACHE.get(cache_key)) is not None and cached[0] == fp:
        return "checks: PASS (cached; unchanged tree)\n" + cached[1]
    auto_formatted = False
    try:
        if fmt and _git_is_dirty():
            fmt_code, fmt_out = _run(fmt, shell=True, timeout=300)
            if fmt_code != 0:
                return (
                    "checks: FAIL\n"
                    + f"format: FAIL (exit {fmt_code})\n"
                    + _tail(fmt_out, 60)
                    + "\n(stopped at first failing step)"
                )
            fp_after = _workspace_fingerprint()
            if fp_after != fp:
                auto_formatted = True
                fp = fp_after
                if fp is not None and (cached := _PASS_CACHE.get(cache_key)) is not None and cached[0] == fp:
                    return (
                        "checks: PASS (cached; unchanged tree)\n"
                        "format: PASS (auto-formatted)\n"
                        + cached[1]
                    )
        check_lines: list[str] = []
        for name, cmd in steps:
            code, out = _run(cmd, shell=True, timeout=600)
            if code == 0:
                check_lines.append(f"{name}: PASS (exit 0)")
                continue
            fail_lines = (["format: PASS (auto-formatted)"] if auto_formatted else []) + check_lines + [
                f"{name}: FAIL (exit {code})",
                _tail(out, 60),
                "(stopped at first failing step)",
            ]
            return "checks: FAIL\n" + "\n".join(fail_lines)
    except SandboxUnavailableError as exc:
        return f"error: blocked net_sandbox: {exc}"
    cached_text = "\n".join(check_lines)
    if fp is not None:
        _PASS_CACHE[cache_key] = (fp, cached_text)
    prefix = "format: PASS (auto-formatted)\n" if auto_formatted else ""
    return "checks: PASS\n" + prefix + cached_text


@tool
def git_commit(message: str) -> str:
    """Commit all changes in the workspace on the current branch. Never pushes.

    Args:
        message: Commit message subject and optional body.
    """
    msg = message.strip()
    if not msg:
        return "error: empty commit message"
    full = f"{msg}\n\n{TRAILER}\n"
    try:
        code, out = _run(["git", "add", "-A"], shell=False, timeout=60)
        if code != 0:
            return f"error: git add failed\n{_tail(out, 20)}"
        code, out = _run(["git", "status", "--porcelain"], shell=False, timeout=60)
        if not out.strip():
            return "nothing to commit"
        code, out = _run(
            [
                "git",
                "-c", "user.name=software-factory",
                "-c", "user.email=factory@users.noreply.github.com",
                "commit", "-m", full,
            ],
            shell=False,
            timeout=60,
        )
        if code != 0:
            return f"error: git commit failed\n{_tail(out, 20)}"
        _, sha = _run(["git", "rev-parse", "--short", "HEAD"], shell=False, timeout=30)
        _, branch = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], shell=False, timeout=30)
    except SandboxUnavailableError as exc:
        return f"error: blocked net_sandbox: {exc}"
    return f"committed {sha.strip()} on {branch.strip()}"
