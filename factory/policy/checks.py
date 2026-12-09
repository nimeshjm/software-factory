"""Deterministic verification that run_checks passed after the final edit. Pure."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class CheckVerification:
    passed: bool
    reason: str


def verify_checks(
    proposal: dict[str, Any],
    result: dict[str, Any] | None,
    factory_cfg: dict[str, Any],
) -> CheckVerification:
    """Confirm proposal.checks_passed is backed by a passing run_checks call after the last edit_file."""
    if not proposal.get("checks_passed"):
        return CheckVerification(False, "proposal reported checks_passed=false")
    checks = (factory_cfg.get("toolchain") or {}).get("checks") or []
    if not checks:
        return CheckVerification(True, "no checks configured")
    calls = (result or {}).get("tool_calls") or []
    last_check_idx: int | None = None
    last_edit_idx: int | None = None
    for idx, call in enumerate(calls):
        if not isinstance(call, dict):
            continue
        name = call.get("name")
        if name == "run_checks":
            last_check_idx = idx
        elif name == "edit_file" and call.get("status") == "ok":
            last_edit_idx = idx
    if last_check_idx is None:
        return CheckVerification(False, "run_checks was not called")
    last_check = calls[last_check_idx]
    if last_check.get("status") != "ok" or last_check.get("target") != "pass":
        return CheckVerification(
            False,
            f"last run_checks did not pass (status={last_check.get('status')}, "
            f"target={last_check.get('target') or 'unknown'})",
        )
    if last_edit_idx is not None and last_edit_idx > last_check_idx:
        return CheckVerification(False, "files were edited after the last passing run_checks")
    return CheckVerification(True, "verified")
