"""Unit tests for deterministic zero-work short-circuit policy."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from factory.policy.short_circuit import short_circuit_proposal
from factory.schemas import (
    IncidentProposal,
    SecurityProposal,
    VerifyProposal,
    proposal_model_for,
)


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def _validate(agent: str, phase: str, proposal: object) -> None:
    model = proposal_model_for(agent, phase)
    assert isinstance(proposal, model)
    model.model_validate(proposal.model_dump())


def _base_security(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "feeds": {
            "code_scanning": {"available": True},
            "dependabot": {"available": True},
            "secret_scanning": {"available": True},
        },
        "code_scanning": [],
        "dependabot": [],
        "secret_scanning": {"count": 0, "types": []},
        "tracked_issues": [],
    }
    data.update(overrides)
    return data


def _base_deploy(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "expected_sha": "abcdef1234567890",
        "observed_sha": "abcdef1234567890",
        "matched": True,
        "elapsed_s": 42,
    }
    data.update(overrides)
    return data


def _base_smoke(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "passed": True,
        "tests": [
            {"name": "health", "status": "passed", "error": None},
            {"name": "home", "status": "passed", "error": None},
        ],
    }
    data.update(overrides)
    return data


def _base_honeycomb(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "enabled": True,
        "liveness": {"events": 12, "min_events": 1, "passed": True, "window_minutes": 10},
        "errors": [],
    }
    data.update(overrides)
    return data


# --- purity ----------------------------------------------------------------


def test_short_circuit_module_is_pure() -> None:
    src = Path(__file__).resolve().parent.parent / "factory" / "policy" / "short_circuit.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    forbidden = {"os", "strands", "httpx", "urllib", "requests", "socket", "subprocess"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not (imported & forbidden)


# --- security-triage -------------------------------------------------------


def test_security_triage_empty_alerts_short_circuits(tmp_path: Path) -> None:
    _write_json(tmp_path / "security.json", _base_security())
    proposal = short_circuit_proposal("security-triage", "triage", tmp_path)
    assert proposal is not None
    _validate("security-triage", "triage", proposal)
    assert isinstance(proposal, SecurityProposal)
    assert proposal.findings == []
    assert proposal.resolved == []


def test_security_triage_partial_feed_tracked_and_open_pr_short_circuits(tmp_path: Path) -> None:
    _write_json(
        tmp_path / "security.json",
        _base_security(
            feeds={
                "code_scanning": {"available": False, "status": 403},
                "dependabot": {"available": True},
                "secret_scanning": {"available": False, "status": 404},
            },
            tracked_issues=[
                {"number": 10, "signature": "code_scanning:rule1:a.py"},
                {"number": 11, "signature": "dependabot:npm:lodash"},
                {"number": 12, "signature": "secret_scanning:github_token"},
            ],
            code_scanning=[{"number": 1, "signature": "code_scanning:rule1:a.py"}],
            dependabot=[
                {"signature": "dependabot:npm:lodash", "open_pr": None},
                {"signature": "dependabot:pip:requests", "open_pr": 99},
            ],
            secret_scanning={
                "count": 1,
                "types": [{"signature": "secret_scanning:github_token", "count": 1}],
            },
        ),
    )
    proposal = short_circuit_proposal("security-triage", "triage", tmp_path)
    assert proposal is not None
    _validate("security-triage", "triage", proposal)


def test_security_triage_missing_or_invalid_file_returns_none(tmp_path: Path) -> None:
    assert short_circuit_proposal("security-triage", "triage", tmp_path) is None
    (tmp_path / "security.json").write_text("{bad json", encoding="utf-8")
    assert short_circuit_proposal("security-triage", "triage", tmp_path) is None
    _write_json(tmp_path / "security.json", ["not", "a", "dict"])
    assert short_circuit_proposal("security-triage", "triage", tmp_path) is None


def test_security_triage_all_feeds_unavailable_returns_none(tmp_path: Path) -> None:
    _write_json(
        tmp_path / "security.json",
        _base_security(
            feeds={
                "code_scanning": {"available": False},
                "dependabot": {"available": False},
                "secret_scanning": {"available": False},
                "extra_feed": {"available": True},
            }
        ),
    )
    assert short_circuit_proposal("security-triage", "triage", tmp_path) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"tracked_issues": ["bad"]},
        {"code_scanning": ["bad"]},
        {"dependabot": ["bad"]},
        {"secret_scanning": {"count": 0, "types": ["bad"]}},
    ],
)
def test_security_triage_malformed_list_elements_return_none(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    _write_json(tmp_path / "security.json", _base_security(**overrides))
    assert short_circuit_proposal("security-triage", "triage", tmp_path) is None


@pytest.mark.parametrize("bad_open_pr", [None, False, True, 0, ""])
def test_security_triage_falsy_or_non_int_open_pr_returns_none(
    tmp_path: Path, bad_open_pr: object
) -> None:
    _write_json(
        tmp_path / "security.json",
        _base_security(dependabot=[{"signature": "dependabot:npm:ws", "open_pr": bad_open_pr}]),
    )
    assert short_circuit_proposal("security-triage", "triage", tmp_path) is None


def test_security_triage_untracked_or_resolved_returns_none(tmp_path: Path) -> None:
    # Untracked code_scanning alert
    _write_json(
        tmp_path / "security.json",
        _base_security(code_scanning=[{"number": 1, "signature": "code_scanning:xss:app.py"}]),
    )
    assert short_circuit_proposal("security-triage", "triage", tmp_path) is None

    # Untracked secret_scanning type
    _write_json(
        tmp_path / "security.json",
        _base_security(
            secret_scanning={"count": 1, "types": [{"signature": "secret_scanning:aws_key", "count": 1}]}
        ),
    )
    assert short_circuit_proposal("security-triage", "triage", tmp_path) is None

    # secret_scanning count > 0 with empty types
    _write_json(
        tmp_path / "security.json",
        _base_security(secret_scanning={"count": 2, "types": []}),
    )
    assert short_circuit_proposal("security-triage", "triage", tmp_path) is None

    # Resolved tracked issue with signature: null, empty string, or missing key
    for tracked in ([{"number": 42, "signature": None}], [{"number": 42, "signature": ""}], [{"number": 42}]):
        _write_json(tmp_path / "security.json", _base_security(tracked_issues=tracked))
        assert short_circuit_proposal("security-triage", "triage", tmp_path) is None


# --- incident-responder ----------------------------------------------------


@pytest.mark.parametrize(
    "hc",
    [
        {"enabled": False, "liveness": None, "errors": []},
        {"enabled": True, "liveness": None, "errors": []},
    ],
)
def test_incident_responder_no_errors_short_circuits(tmp_path: Path, hc: dict[str, object]) -> None:
    _write_json(tmp_path / "honeycomb.json", hc)
    proposal = short_circuit_proposal("incident-responder", "respond", tmp_path)
    assert proposal is not None
    _validate("incident-responder", "respond", proposal)
    assert isinstance(proposal, IncidentProposal)
    assert proposal.incidents == []


def test_incident_responder_non_zero_work_returns_none(tmp_path: Path) -> None:
    # Missing file
    assert short_circuit_proposal("incident-responder", "respond", tmp_path) is None

    # error set
    _write_json(tmp_path / "honeycomb.json", {"enabled": True, "errors": [], "error": "query failed"})
    assert short_circuit_proposal("incident-responder", "respond", tmp_path) is None

    # non-empty errors
    _write_json(
        tmp_path / "honeycomb.json",
        {"enabled": True, "errors": [{"signature": "TypeError", "count": 3}]},
    )
    assert short_circuit_proposal("incident-responder", "respond", tmp_path) is None

    # enabled missing or invalid
    _write_json(tmp_path / "honeycomb.json", {"errors": []})
    assert short_circuit_proposal("incident-responder", "respond", tmp_path) is None
    _write_json(tmp_path / "honeycomb.json", {"enabled": "true", "errors": []})
    assert short_circuit_proposal("incident-responder", "respond", tmp_path) is None


@pytest.mark.parametrize(
    "hc",
    [
        {"enabled": False, "liveness": None, "errors": []},
        {"enabled": True, "liveness": None, "errors": []},
    ],
)
def test_incident_responder_webhook_payload_bypasses_short_circuit(
    tmp_path: Path, hc: dict[str, object]
) -> None:
    _write_json(tmp_path / "honeycomb.json", hc)
    _write_json(
        tmp_path / "webhook.json",
        {"source": "honeycomb-trigger", "subject": "webhook:honeycomb-trigger:t1", "payload": {"status": "TRIGGERED"}},
    )
    assert short_circuit_proposal("incident-responder", "respond", tmp_path) is None


# --- verifier --------------------------------------------------------------


def test_verifier_matched_with_liveness_and_pr_json_short_circuits(tmp_path: Path) -> None:
    _write_json(tmp_path / "deploy.json", _base_deploy())
    _write_json(tmp_path / "smoke.json", _base_smoke())
    _write_json(tmp_path / "honeycomb.json", _base_honeycomb())
    _write_json(tmp_path / "pr.json", {"number": 7})

    proposal = short_circuit_proposal("verifier", "verify", tmp_path)
    assert proposal is not None
    _validate("verifier", "verify", proposal)
    assert isinstance(proposal, VerifyProposal)
    assert proposal.outcome == "pass"
    assert proposal.bug is None
    assert proposal.pr_comment == proposal.evidence_md
    assert "matched abcdef1 in 42s" in proposal.evidence_md
    assert "2 test(s) passed" in proposal.evidence_md
    assert "liveness passed (12 events), 0 errors" in proposal.evidence_md


def test_verifier_skipped_deploy_disabled_hc_no_pr_short_circuits(tmp_path: Path) -> None:
    _write_json(tmp_path / "deploy.json", {"skipped": True})
    _write_json(tmp_path / "smoke.json", _base_smoke(tests=[]))
    _write_json(tmp_path / "honeycomb.json", {"enabled": False, "liveness": None, "errors": []})

    proposal = short_circuit_proposal("verifier", "verify", tmp_path)
    assert proposal is not None
    _validate("verifier", "verify", proposal)
    assert isinstance(proposal, VerifyProposal)
    assert proposal.outcome == "pass"
    assert proposal.pr_comment is None
    assert "skipped" in proposal.evidence_md
    assert "0 test(s) passed" in proposal.evidence_md
    assert "disabled" in proposal.evidence_md


def test_verifier_skipped_smoke_test_and_omitted_elapsed_short_circuits(tmp_path: Path) -> None:
    _write_json(tmp_path / "deploy.json", {"expected_sha": "abcdef1234", "matched": True})
    _write_json(
        tmp_path / "smoke.json",
        _base_smoke(
            tests=[
                {"name": "health", "status": "passed", "error": None},
                {"name": "auth", "status": "skipped", "error": None},
            ]
        ),
    )
    _write_json(tmp_path / "honeycomb.json", _base_honeycomb())

    proposal = short_circuit_proposal("verifier", "verify", tmp_path)
    assert proposal is not None
    _validate("verifier", "verify", proposal)
    assert isinstance(proposal, VerifyProposal)
    assert "matched abcdef1;" in proposal.evidence_md
    assert "2 test(s) passed" in proposal.evidence_md


@pytest.mark.parametrize("missing", ["deploy.json", "smoke.json", "honeycomb.json"])
def test_verifier_missing_input_returns_none(tmp_path: Path, missing: str) -> None:
    files = {
        "deploy.json": _base_deploy(),
        "smoke.json": _base_smoke(),
        "honeycomb.json": _base_honeycomb(),
    }
    for name, payload in files.items():
        if name != missing:
            _write_json(tmp_path / name, payload)
    assert short_circuit_proposal("verifier", "verify", tmp_path) is None


def test_verifier_failures_return_none(tmp_path: Path) -> None:
    def reset() -> None:
        _write_json(tmp_path / "deploy.json", _base_deploy())
        _write_json(tmp_path / "smoke.json", _base_smoke())
        _write_json(tmp_path / "honeycomb.json", _base_honeycomb())

    # deploy.matched = False
    reset()
    _write_json(tmp_path / "deploy.json", _base_deploy(matched=False))
    assert short_circuit_proposal("verifier", "verify", tmp_path) is None

    # smoke.passed = False
    reset()
    _write_json(tmp_path / "smoke.json", _base_smoke(passed=False))
    assert short_circuit_proposal("verifier", "verify", tmp_path) is None

    # failed test inside smoke.tests even when passed=True
    reset()
    _write_json(
        tmp_path / "smoke.json",
        _base_smoke(tests=[{"name": "health", "status": "failed", "error": "500"}]),
    )
    assert short_circuit_proposal("verifier", "verify", tmp_path) is None

    # honeycomb.error
    reset()
    _write_json(tmp_path / "honeycomb.json", _base_honeycomb(error="query failed"))
    assert short_circuit_proposal("verifier", "verify", tmp_path) is None

    # liveness.passed = False
    reset()
    _write_json(
        tmp_path / "honeycomb.json",
        _base_honeycomb(liveness={"events": 0, "min_events": 1, "passed": False}),
    )
    assert short_circuit_proposal("verifier", "verify", tmp_path) is None

    # non-empty honeycomb.errors
    reset()
    _write_json(
        tmp_path / "honeycomb.json",
        _base_honeycomb(errors=[{"signature": "Boom", "count": 1}]),
    )
    assert short_circuit_proposal("verifier", "verify", tmp_path) is None


# --- other agents/phases ---------------------------------------------------


@pytest.mark.parametrize(
    ("agent", "phase"),
    [
        ("triage", "triage"),
        ("builder", "research"),
        ("builder", "plan"),
        ("builder", "implement"),
        ("builder", "revise"),
        ("bug-fixer", "implement"),
        ("reviewer", "review"),
        ("security-triage", "respond"),
        ("incident-responder", "triage"),
        ("verifier", "triage"),
    ],
)
def test_other_agents_and_phases_return_none(tmp_path: Path, agent: str, phase: str) -> None:
    _write_json(tmp_path / "security.json", _base_security())
    _write_json(tmp_path / "deploy.json", _base_deploy())
    _write_json(tmp_path / "smoke.json", _base_smoke())
    _write_json(tmp_path / "honeycomb.json", _base_honeycomb())
    assert short_circuit_proposal(agent, phase, tmp_path) is None
