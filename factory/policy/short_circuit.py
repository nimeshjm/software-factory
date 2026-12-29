"""Deterministic pre-model zero-work short-circuits for polling/verification agents. Pure."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..schemas.models import IncidentProposal, SecurityProposal, VerifyProposal

_SECURITY_FEEDS = ("code_scanning", "dependabot", "secret_scanning")


def _load_dict(path: Path) -> dict[str, Any] | None:
    """Return the parsed JSON dict from ``path``, or ``None`` if missing, invalid, or not a dict."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _security_triage(inputs: Path) -> SecurityProposal | None:
    data = _load_dict(inputs / "security.json")
    if data is None:
        return None
    feeds = data.get("feeds")
    if not isinstance(feeds, dict) or not any(
        isinstance(feeds.get(name), dict) and feeds[name].get("available") is True
        for name in _SECURITY_FEEDS
    ):
        return None

    tracked = data.get("tracked_issues") or []
    if not isinstance(tracked, list):
        return None
    tracked_sigs: set[str] = set()
    for item in tracked:
        if not isinstance(item, dict):
            return None
        sig = item.get("signature")
        if not isinstance(sig, str) or not sig:
            return None
        tracked_sigs.add(sig)

    code_scanning = data.get("code_scanning") or []
    if not isinstance(code_scanning, list):
        return None
    for alert in code_scanning:
        if not isinstance(alert, dict) or alert.get("signature") not in tracked_sigs:
            return None

    dependabot = data.get("dependabot") or []
    if not isinstance(dependabot, list):
        return None
    for group in dependabot:
        if not isinstance(group, dict):
            return None
        if not _is_positive_int(group.get("open_pr")) and group.get("signature") not in tracked_sigs:
            return None

    ss = data.get("secret_scanning") or {}
    if not isinstance(ss, dict):
        return None
    types = ss.get("types") or []
    if not isinstance(types, list):
        return None
    for t in types:
        if not isinstance(t, dict) or t.get("signature") not in tracked_sigs:
            return None
    try:
        secret_count = int(ss.get("count") or 0)
    except (TypeError, ValueError):
        return None
    if secret_count > 0 and not types:
        return None

    return SecurityProposal(
        findings=[],
        resolved=[],
        summary="No untracked security alerts or resolved tracked issues (deterministic short-circuit).",
    )


def _incident_responder(inputs: Path) -> IncidentProposal | None:
    if (inputs / "webhook.json").exists():
        return None
    hc = _load_dict(inputs / "honeycomb.json")
    if hc is None or hc.get("error"):
        return None
    if hc.get("enabled") is False or (
        hc.get("enabled") is True and isinstance(hc.get("errors"), list) and len(hc["errors"]) == 0
    ):
        return IncidentProposal(
            incidents=[],
            summary="No Honeycomb production errors to triage (deterministic short-circuit).",
        )
    return None


def _verifier(inputs: Path) -> VerifyProposal | None:
    deploy = _load_dict(inputs / "deploy.json")
    smoke = _load_dict(inputs / "smoke.json")
    hc = _load_dict(inputs / "honeycomb.json")
    if deploy is None or smoke is None or hc is None:
        return None

    deploy_ok = (deploy.get("skipped") is True) or (deploy.get("matched") is True)
    tests = smoke.get("tests")
    smoke_ok = (
        smoke.get("passed") is True
        and isinstance(tests, list)
        and all(isinstance(t, dict) and t.get("status") != "failed" for t in tests)
    )
    hc_ok = (not hc.get("error")) and (
        hc.get("enabled") is False
        or (
            hc.get("enabled") is True
            and isinstance(hc.get("liveness"), dict)
            and hc["liveness"].get("passed") is True
            and isinstance(hc.get("errors"), list)
            and len(hc["errors"]) == 0
        )
    )
    if not (deploy_ok and smoke_ok and hc_ok):
        return None

    assert isinstance(tests, list)
    if deploy.get("skipped") is True:
        deploy_part = "skipped"
    else:
        sha = str(deploy.get("expected_sha") or "")[:7]
        elapsed = deploy.get("elapsed_s")
        elapsed_part = f" in {elapsed}s" if elapsed is not None and elapsed != "" else ""
        deploy_part = f"matched {sha}{elapsed_part}"
    smoke_part = f"{len(tests)} test(s) passed"
    hc_part = (
        "disabled"
        if hc.get("enabled") is False
        else f"liveness passed ({hc['liveness'].get('events')} events), 0 errors"
    )
    evidence_md = (
        f"Verification passed (deterministic short-circuit): "
        f"deploy {deploy_part}; smoke {smoke_part}; honeycomb {hc_part}."
    )
    pr_comment = evidence_md if (inputs / "pr.json").is_file() else None
    return VerifyProposal(outcome="pass", evidence_md=evidence_md, bug=None, pr_comment=pr_comment)


def short_circuit_proposal(agent: str, phase: str, inputs: Path) -> BaseModel | None:
    """Return a zero-work proposal when deterministic inputs prove no model work is needed, else ``None``."""
    if (agent, phase) == ("security-triage", "triage"):
        return _security_triage(inputs)
    if (agent, phase) == ("incident-responder", "respond"):
        return _incident_responder(inputs)
    if (agent, phase) == ("verifier", "verify"):
        return _verifier(inputs)
    return None
