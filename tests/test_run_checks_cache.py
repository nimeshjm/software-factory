"""Tests for run_checks auto-format and git-fingerprinted pass cache."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from factory.tools import shell


def _git(ws: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True)


def _init_git(ws: Path) -> Path:
    _git(ws, "init", "-q")
    _git(ws, "config", "user.name", "Test User")
    _git(ws, "config", "user.email", "test@example.com")
    tracked = ws / "tracked.txt"
    tracked.write_text("clean\n")
    _git(ws, "add", "tracked.txt")
    _git(ws, "commit", "-q", "-m", "initial")
    return tracked


def _count(counter: Path) -> int:
    if not counter.exists():
        return 0
    return len(counter.read_text().splitlines())


def test_auto_format_runs_when_dirty_and_allows_check_to_pass(ws, tmp_path, set_prof):
    tracked = _init_git(ws)
    tracked.write_text("needs-format   \n")
    fmt_counter = tmp_path / "fmt.count"
    chk_counter = tmp_path / "chk.count"

    fmt_cmd = (
        f"printf 'x\\n' >> '{fmt_counter}' && "
        "python3 -c \"from pathlib import Path; p = Path('tracked.txt'); "
        "p.write_text('\\n'.join(l.rstrip() for l in p.read_text().splitlines()) + '\\n')\""
    )
    chk_cmd = (
        f"printf 'x\\n' >> '{chk_counter}' && "
        "python3 -c \"import sys; from pathlib import Path; "
        "sys.exit(0 if not any(l.endswith(' ') for l in Path('tracked.txt').read_text().splitlines()) else 1)\""
    )
    set_prof(toolchain={"format": fmt_cmd, "checks": [{"name": "fmt-check", "run": chk_cmd}]})

    res = shell.run_checks()
    assert res == (
        "checks: PASS\n"
        "format: PASS (auto-formatted)\n"
        "fmt-check: PASS (exit 0)"
    )
    assert _count(fmt_counter) == 1
    assert _count(chk_counter) == 1
    assert tracked.read_text() == "needs-format\n"


def test_auto_format_skipped_when_none(ws, tmp_path, set_prof):
    tracked = _init_git(ws)
    tracked.write_text("dirty\n")
    chk_counter = tmp_path / "chk.count"

    set_prof(toolchain={"format": None, "checks": [{"name": "test", "run": f"printf 'x\\n' >> '{chk_counter}'"}]})

    res = shell.run_checks()
    assert res == "checks: PASS\ntest: PASS (exit 0)"
    assert "auto-formatted" not in res
    assert _count(chk_counter) == 1


def test_auto_format_skipped_when_tree_clean(ws, tmp_path, set_prof):
    _init_git(ws)
    fmt_counter = tmp_path / "fmt.count"
    chk_counter = tmp_path / "chk.count"

    set_prof(toolchain={
        "format": f"printf 'x\\n' >> '{fmt_counter}' && exit 1",
        "checks": [{"name": "test", "run": f"printf 'x\\n' >> '{chk_counter}'"}],
    })

    res = shell.run_checks()
    assert res == "checks: PASS\ntest: PASS (exit 0)"
    assert _count(fmt_counter) == 0
    assert _count(chk_counter) == 1


def test_auto_format_failure_fails_fast_and_skips_checks(ws, tmp_path, set_prof):
    tracked = _init_git(ws)
    tracked.write_text("dirty\n")
    chk_counter = tmp_path / "chk.count"

    set_prof(toolchain={
        "format": "echo 'syntax error in fmt'; exit 2",
        "checks": [{"name": "test", "run": f"printf 'x\\n' >> '{chk_counter}'"}],
    })

    res = shell.run_checks()
    assert res.startswith("checks: FAIL\n")
    assert "format: FAIL (exit 2)" in res
    assert "syntax error in fmt" in res
    assert "(stopped at first failing step)" in res
    assert _count(chk_counter) == 0


def test_pass_cache_hits_on_unchanged_tree(ws, tmp_path, set_prof):
    tracked = _init_git(ws)
    chk_counter = tmp_path / "chk.count"
    fmt_cmd = (
        "python3 -c \"from pathlib import Path; p = Path('tracked.txt'); "
        "p.write_text('\\n'.join(l.rstrip() for l in p.read_text().splitlines()) + '\\n')\""
    )

    set_prof(toolchain={
        "format": fmt_cmd,
        "checks": [{"name": "test", "run": f"printf 'x\\n' >> '{chk_counter}'"}],
    })

    res1 = shell.run_checks()
    assert res1 == "checks: PASS\ntest: PASS (exit 0)"
    assert _count(chk_counter) == 1

    res2 = shell.run_checks()
    assert res2 == "checks: PASS (cached; unchanged tree)\ntest: PASS (exit 0)"
    assert _count(chk_counter) == 1

    # Re-introducing formatting whitespace that formatter reverts back to cached tree hits post-format cache
    tracked.write_text("clean   \n")
    res3 = shell.run_checks()
    assert res3 == (
        "checks: PASS (cached; unchanged tree)\n"
        "format: PASS (auto-formatted)\n"
        "test: PASS (exit 0)"
    )
    assert _count(chk_counter) == 1


def test_cache_invalidated_by_tracked_or_untracked_edit(ws, tmp_path, set_prof):
    tracked = _init_git(ws)
    chk_counter = tmp_path / "chk.count"

    set_prof(toolchain={"checks": [{"name": "test", "run": f"printf 'x\\n' >> '{chk_counter}'"}]})

    assert shell.run_checks().startswith("checks: PASS\n")
    assert _count(chk_counter) == 1

    # Tracked file edit invalidates cache
    tracked.write_text("changed\n")
    assert shell.run_checks().startswith("checks: PASS\n")
    assert _count(chk_counter) == 2

    # Unchanged again hits cache
    assert shell.run_checks().startswith("checks: PASS (cached; unchanged tree)\n")
    assert _count(chk_counter) == 2

    # Staging tracked change invalidates cache
    _git(ws, "add", "tracked.txt")
    assert shell.run_checks().startswith("checks: PASS\n")
    assert _count(chk_counter) == 3

    # New untracked file invalidates cache
    untracked = ws / "extra.txt"
    untracked.write_text("v1\n")
    assert shell.run_checks().startswith("checks: PASS\n")
    assert _count(chk_counter) == 4

    assert shell.run_checks().startswith("checks: PASS (cached; unchanged tree)\n")
    assert _count(chk_counter) == 4

    # Editing untracked file invalidates cache
    untracked.write_text("v2\n")
    assert shell.run_checks().startswith("checks: PASS\n")
    assert _count(chk_counter) == 5


def test_failing_checks_never_cached(ws, tmp_path, set_prof):
    _init_git(ws)
    chk_counter = tmp_path / "chk.count"

    set_prof(toolchain={"checks": [{"name": "test", "run": f"printf 'x\\n' >> '{chk_counter}' && exit 1"}]})

    res1 = shell.run_checks()
    res2 = shell.run_checks()
    assert res1.startswith("checks: FAIL\n")
    assert res2.startswith("checks: FAIL\n")
    assert _count(chk_counter) == 2


def test_non_git_workspace_runs_checks_cleanly(ws, tmp_path, set_prof):
    chk_counter = tmp_path / "chk.count"
    set_prof(toolchain={
        "format": "exit 99",
        "checks": [{"name": "test", "run": f"printf 'x\\n' >> '{chk_counter}'"}],
    })

    assert shell._workspace_fingerprint() is None
    assert shell.run_checks() == "checks: PASS\ntest: PASS (exit 0)"
    assert shell.run_checks() == "checks: PASS\ntest: PASS (exit 0)"
    assert _count(chk_counter) == 2


def test_unborn_head_and_untracked_symlink_fingerprint(ws, tmp_path, set_prof):
    _git(ws, "init", "-q")
    link = ws / "sym"
    link.symlink_to("target_a")
    chk_counter = tmp_path / "chk.count"
    set_prof(toolchain={"checks": [{"name": "test", "run": f"printf 'x\\n' >> '{chk_counter}'"}]})

    assert shell.run_checks().startswith("checks: PASS\n")
    assert _count(chk_counter) == 1
    assert shell.run_checks().startswith("checks: PASS (cached; unchanged tree)\n")
    assert _count(chk_counter) == 1

    link.unlink()
    link.symlink_to("target_b")
    assert shell.run_checks().startswith("checks: PASS\n")
    assert _count(chk_counter) == 2


def test_run_bytes_timeout(ws):
    code, out = shell._run_bytes(["sleep", "5"], timeout=0.1)
    assert code == 124
    assert out == b""


def test_auto_formatted_line_is_ephemeral_and_not_cached(ws, tmp_path, set_prof):
    tracked = _init_git(ws)
    tracked.write_text("clean   \n")
    chk_counter = tmp_path / "chk.count"
    fmt_cmd = (
        "python3 -c \"from pathlib import Path; p = Path('tracked.txt'); "
        "p.write_text('\\n'.join(l.rstrip() for l in p.read_text().splitlines()) + '\\n')\""
    )
    set_prof(toolchain={
        "format": fmt_cmd,
        "checks": [{"name": "test", "run": f"printf 'x\\n' >> '{chk_counter}'"}],
    })

    # Run 1: dirty tree -> auto-formatted once, checks run
    res1 = shell.run_checks()
    assert res1 == "checks: PASS\nformat: PASS (auto-formatted)\ntest: PASS (exit 0)"
    assert res1.count("format: PASS (auto-formatted)") == 1
    assert _count(chk_counter) == 1

    # Run 2: unchanged clean tree -> cached hit, NO auto-formatted line
    res2 = shell.run_checks()
    assert res2 == "checks: PASS (cached; unchanged tree)\ntest: PASS (exit 0)"
    assert "auto-formatted" not in res2
    assert _count(chk_counter) == 1

    # Run 3: re-dirtied -> formatter restores cached fp -> cached hit with auto-formatted EXACTLY once
    tracked.write_text("clean   \n")
    res3 = shell.run_checks()
    assert res3 == (
        "checks: PASS (cached; unchanged tree)\n"
        "format: PASS (auto-formatted)\n"
        "test: PASS (exit 0)"
    )
    assert res3.count("format: PASS (auto-formatted)") == 1
    assert _count(chk_counter) == 1


@pytest.mark.parametrize("failing_subcmd,rc", [
    ("status", 128),
    ("diff", 124),
    ("diff_cached", 2),
    ("ls-files", 1),
])
def test_workspace_fingerprint_fails_closed_on_git_error_or_timeout(ws, monkeypatch, failing_subcmd, rc):
    def fake_run_bytes(args: list[str], timeout: float = 30) -> tuple[int, bytes]:
        if len(args) >= 2 and args[0] == "git":
            if failing_subcmd == "status" and args[1] == "status":
                return rc, b""
            if failing_subcmd == "diff" and args[1] == "diff" and "--cached" not in args:
                return rc, b""
            if failing_subcmd == "diff_cached" and args[1] == "diff" and "--cached" in args:
                return rc, b""
            if failing_subcmd == "ls-files" and args[1] == "ls-files":
                return rc, b""
        if args == ["git", "rev-parse", "--is-inside-work-tree"]:
            return 0, b"true\n"
        if args == ["git", "rev-parse", "HEAD"]:
            return 0, b"deadbeef\n"
        return 0, b""

    monkeypatch.setattr(shell, "_run_bytes", fake_run_bytes)
    assert shell._workspace_fingerprint() is None


def test_tracked_binary_file_modification_invalidates_cache(ws, tmp_path, set_prof):
    _init_git(ws)
    bin_file = ws / "blob.bin"
    bin_file.write_bytes(b"\x00\x01\x02")
    _git(ws, "add", "blob.bin")
    _git(ws, "commit", "-q", "-m", "add binary")

    chk_counter = tmp_path / "chk.count"
    set_prof(toolchain={"checks": [{"name": "test", "run": f"printf 'x\\n' >> '{chk_counter}'"}]})

    assert shell.run_checks().startswith("checks: PASS\n")
    assert _count(chk_counter) == 1

    assert shell.run_checks().startswith("checks: PASS (cached; unchanged tree)\n")
    assert _count(chk_counter) == 1

    bin_file.write_bytes(b"\x00\x01\x03")
    assert shell.run_checks().startswith("checks: PASS\n")
    assert _count(chk_counter) == 2
