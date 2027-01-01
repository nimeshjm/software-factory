"""Unit tests for scripts/canary-rollout.sh with mocked wrangler, Playwright, and Honeycomb."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from factory.schemas.target_profile import TargetProfile

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "canary-rollout.sh"
PREV_ID = "11111111-1111-4111-8111-111111111111"
NEW_ID = "22222222-2222-4222-8222-222222222222"


def _make_smoke_dir(tmp_path: Path) -> Path:
    smoke = tmp_path / "smoke"
    smoke.mkdir()
    shutil.copy2(ROOT / "smoke" / "to-smoke-json.mjs", smoke / "to-smoke-json.mjs")
    return smoke


def _pw_report(passed: bool = True) -> dict[str, Any]:
    return {
        "suites": [
            {
                "title": "http.spec.ts",
                "specs": [
                    {
                        "title": "GET /status",
                        "tests": [
                            {
                                "results": [
                                    {
                                        "status": "passed" if passed else "failed",
                                        "error": None if passed else {"message": "expected 200 got 500"},
                                    }
                                ]
                            }
                        ],
                    }
                ],
            }
        ]
    }


def _hc_payload(
    *,
    events: int = 100,
    passed: bool = True,
    errors: list[dict[str, Any]] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "enabled": True,
        "liveness": {"events": events, "min_events": 0, "passed": passed, "window_minutes": 15},
        "errors": errors if errors is not None else [],
    }
    if error is not None:
        doc["error"] = error
    return doc


def _write_exec(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _setup_harness(
    tmp_path: Path,
    *,
    deployments: list[dict[str, Any]] | None = None,
    upload_rc: int = 0,
    upload_text: str | None = None,
    deploy_fail_match: str = "",
    smoke_seq: list[bool] | None = None,
    hc_seq: list[dict[str, Any] | int] | None = None,
    real_hc_script: bool = False,
    stub_python_body: str = "",
) -> dict[str, Any]:
    state = tmp_path / "state"
    state.mkdir(parents=True)
    smoke_dir = _make_smoke_dir(tmp_path)
    report_file = tmp_path / "report.json"
    w_log = state / "wrangler.log"
    hc_count = state / "hc.count"
    pw_count = state / "pw.count"
    captured_profile = state / "profile.json"

    if deployments is None:
        deployments = [{"created_on": "2027-01-01T00:00:00Z", "versions": [{"version_id": PREV_ID, "percentage": 100}]}]
    (state / "deployments.json").write_text(json.dumps(deployments), encoding="utf-8")

    if upload_text is None:
        upload_text = f"\x1b[32mUploaded factory-control-plane\x1b[0m\nWorker Version ID: \x1b[1m{NEW_ID}\x1b[0m\n"
    (state / "upload.txt").write_text(upload_text, encoding="utf-8")

    wrangler = _write_exec(
        state / "wrangler",
        f"""
echo "$*" >> "{w_log}"
if [ "$1" = "deployments" ] && [ "$2" = "list" ]; then
  echo "▲ [WARNING] proxy detected" >&2
  cat "{state}/deployments.json"
  exit 0
fi
if [ "$1" = "versions" ] && [ "$2" = "upload" ]; then
  if [[ " $* " == *" --dry-run "* ]]; then
    echo "--dry-run: exiting now."
    exit {upload_rc}
  fi
  cat "{state}/upload.txt"
  exit {upload_rc}
fi
if [ "$1" = "versions" ] && [ "$2" = "deploy" ]; then
  if [ -n "{deploy_fail_match}" ] && [[ "$*" == *"{deploy_fail_match}"* ]]; then
    echo "simulated deploy failure" >&2
    exit 1
  fi
  echo "Deployed version(s)"
  exit 0
fi
echo "unexpected wrangler call: $*" >&2
exit 99
""",
    )

    seq_pw = smoke_seq if smoke_seq is not None else [True]
    (state / "pw_seq.json").write_text(json.dumps([_pw_report(p) for p in seq_pw]), encoding="utf-8")
    playwright = _write_exec(
        state / "playwright",
        f"""
cp "$FACTORY_PROFILE" "{captured_profile}"
n=0
[ -f "{pw_count}" ] && n="$(cat "{pw_count}")"
echo $((n + 1)) > "{pw_count}"
jq -c --argjson i "$n" 'if $i < length then .[$i] else .[-1] end' "{state}/pw_seq.json" > playwright-report.json
passed="$(jq -r '.suites[0].specs[0].tests[0].results[0].status' playwright-report.json)"
if [ "$passed" = "passed" ]; then exit 0; fi
exit 1
""",
    )

    env = {k: v for k, v in os.environ.items() if not k.startswith("CANARY_") and k not in ("FACTORY_URL", "HONEYCOMB_QUERY_KEY")}
    env.update(
        WRANGLER_BIN=str(wrangler),
        PLAYWRIGHT_BIN=str(playwright),
        SMOKE_DIR=str(smoke_dir),
        FACTORY_URL="https://factory.example.workers.dev/",
        HONEYCOMB_QUERY_KEY="test-key-id:test-secret",
        CANARY_SOAK_S="0",
        CANARY_SMOKE_RETRY_S="0",
        CANARY_SLO_RETRY_S="0",
        CANARY_COMMIT_SHA="abcdef1234567890",
        CANARY_REPORT_FILE=str(report_file),
    )

    if real_hc_script:
        stub_py = _write_exec(state / "stub_python", stub_python_body)
        env["FACTORY_PYTHON"] = str(stub_py)
    else:
        seq_hc = hc_seq if hc_seq is not None else [_hc_payload()]
        (state / "hc_seq.json").write_text(json.dumps(seq_hc), encoding="utf-8")
        hc_script = _write_exec(
            state / "honeycomb-query.sh",
            f"""
n=0
[ -f "{hc_count}" ] && n="$(cat "{hc_count}")"
echo $((n + 1)) > "{hc_count}"
item="$(jq -c --argjson i "$n" 'if $i < length then .[$i] else .[-1] end' "{state}/hc_seq.json")"
if jq -e 'type == "number"' >/dev/null 2>&1 <<<"$item"; then
  exit "$(jq -r '.' <<<"$item")"
fi
printf '%s\\n' "$item" > "$INPUTS_DIR/honeycomb.json"
exit 0
""",
        )
        env["HONEYCOMB_QUERY_SCRIPT"] = str(hc_script)

    return {
        "env": env,
        "report_file": report_file,
        "w_log": w_log,
        "hc_count": hc_count,
        "pw_count": pw_count,
        "captured_profile": captured_profile,
    }


def _run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(SCRIPT), *args], env=env, capture_output=True, text=True, check=False)


def _read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _read_count(path: Path) -> int:
    return int(path.read_text(encoding="utf-8").strip()) if path.exists() else 0


def test_happy_path_staged_promotion(tmp_path: Path) -> None:
    h = _setup_harness(tmp_path)
    p = _run(h["env"])
    assert p.returncode == 0, p.stderr

    calls = _read_lines(h["w_log"])
    assert calls[0] == "deployments list --json"
    assert calls[1] == "versions upload --tag abcdef123456 --message canary rollout abcdef123456"
    assert calls[2] == f"versions deploy {PREV_ID}@90% {NEW_ID}@10% --yes --message canary abcdef123456 stage 10%"
    assert calls[3] == f"versions deploy {PREV_ID}@50% {NEW_ID}@50% --yes --message canary abcdef123456 stage 50%"
    assert calls[4] == f"versions deploy {NEW_ID}@100% --yes --message canary abcdef123456 stage 100%"
    assert len(calls) == 5

    # Generated profile conforms strictly to TargetProfile (extra="forbid")
    prof_data = json.loads(h["captured_profile"].read_text(encoding="utf-8"))
    prof = TargetProfile.model_validate(prof_data)
    assert prof.smoke.paths == ["/status", "/dashboard"]
    assert prof.honeycomb.enabled is True
    assert prof.honeycomb.dataset == "factory"
    assert prof.honeycomb.environment == "software-factory"

    report = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert report["status"] == "promoted"
    assert report["previous_version_id"] == PREV_ID
    assert report["new_version_id"] == NEW_ID
    assert report["rolled_back"] is False
    assert report["failed_stage"] is None
    assert [s["percentage"] for s in report["stages"]] == [10, 50, 100]
    assert all(s["status"] == "pass" for s in report["stages"])


def test_smoke_failure_at_10_rolls_back(tmp_path: Path) -> None:
    h = _setup_harness(tmp_path, smoke_seq=[False])
    p = _run(h["env"])
    assert p.returncode == 4, p.stderr

    calls = _read_lines(h["w_log"])
    assert any(f"{NEW_ID}@10%" in c for c in calls)
    assert not any(f"{NEW_ID}@50%" in c for c in calls)
    assert not any(f"{NEW_ID}@100%" in c for c in calls)
    assert calls[-1].startswith(f"versions deploy {PREV_ID}@100% --yes --message rollback from {NEW_ID}")
    assert _read_count(h["pw_count"]) == 3

    report = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert report["status"] == "rolled_back"
    assert report["rolled_back"] is True
    assert report["failed_stage"] == 10


def test_smoke_transient_failure_recovers_on_retry(tmp_path: Path) -> None:
    h = _setup_harness(tmp_path, smoke_seq=[False, True])
    p = _run(h["env"])
    assert p.returncode == 0, p.stderr
    assert _read_count(h["pw_count"]) == 4  # stage 10: 2 attempts; stage 50: 1; stage 100: 1
    report = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert report["status"] == "promoted"


def test_slo_breach_at_50_rolls_back_immediately_without_retry(tmp_path: Path) -> None:
    breach = _hc_payload(
        events=50,
        passed=True,
        errors=[{"signature": "tick.error|boom", "count": 2, "last_seen": "2099-01-01T00:00:00Z"}],
    )
    h = _setup_harness(tmp_path, hc_seq=[_hc_payload(events=100), breach])
    p = _run(h["env"])
    assert p.returncode == 4, p.stderr

    calls = _read_lines(h["w_log"])
    assert any(f"{NEW_ID}@50%" in c for c in calls)
    assert not any(f"{NEW_ID}@100%" in c for c in calls)
    assert calls[-1].startswith(f"versions deploy {PREV_ID}@100% --yes --message rollback from {NEW_ID}")
    # Stage 10 used 1 Honeycomb call; stage 50 breached deterministically on 1 call (no retry).
    assert _read_count(h["hc_count"]) == 2

    report = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert report["status"] == "rolled_back"
    assert report["failed_stage"] == 50
    assert report["stages"][1]["slo"] == "fail"


def test_slo_within_budget_and_stale_errors_pass(tmp_path: Path) -> None:
    ok_hc = _hc_payload(
        events=200,
        passed=True,
        errors=[
            {"signature": "tick.error|fresh", "count": 1, "last_seen": "2099-01-01T00:00:00Z"},
            {"signature": "tick.error|stale", "count": 99, "last_seen": "2020-01-01T00:00:00Z"},
        ],
    )
    h = _setup_harness(tmp_path, hc_seq=[ok_hc])
    p = _run(h["env"])
    assert p.returncode == 0, p.stderr
    report = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert report["status"] == "promoted"
    assert report["stages"][0]["error_count"] == 1
    assert report["stages"][0]["total_events"] == 200


def test_honeycomb_query_error_retries_and_fails_closed(tmp_path: Path) -> None:
    h = _setup_harness(tmp_path, hc_seq=[_hc_payload(error="honeycomb query failed")])
    p = _run(h["env"])
    assert p.returncode == 4, p.stderr
    assert _read_count(h["hc_count"]) == 2  # CANARY_SLO_ATTEMPTS default = 2
    report = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert report["status"] == "rolled_back"
    assert report["stages"][0]["slo"] == "query_error"


def test_rollback_failure_exits_5(tmp_path: Path) -> None:
    h = _setup_harness(tmp_path, smoke_seq=[False], deploy_fail_match=f"{PREV_ID}@100%")
    p = _run(h["env"])
    assert p.returncode == 5, p.stderr
    report = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert report["status"] == "rollback_failed"
    assert report["rolled_back"] is False


@pytest.mark.parametrize(
    ("upload_rc", "upload_text"),
    [
        (1, "boom upload error\n"),
        (0, "Uploaded without a version id\n"),
    ],
)
def test_upload_failure_exits_3_without_deploy(tmp_path: Path, upload_rc: int, upload_text: str) -> None:
    h = _setup_harness(tmp_path, upload_rc=upload_rc, upload_text=upload_text)
    p = _run(h["env"])
    assert p.returncode == 3, p.stderr
    calls = _read_lines(h["w_log"])
    assert not any(c.startswith("versions deploy") for c in calls)
    report = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert report["status"] == "upload_failed"


def test_bootstrap_deploy_success_and_failure(tmp_path: Path) -> None:
    ok = _setup_harness(tmp_path / "ok", deployments=[])
    p_ok = _run(ok["env"])
    assert p_ok.returncode == 0, p_ok.stderr
    assert _read_lines(ok["w_log"])[2] == f"versions deploy {NEW_ID}@100% --yes --message canary abcdef123456 stage 100%"
    assert json.loads(ok["report_file"].read_text(encoding="utf-8"))["status"] == "promoted"

    bad = _setup_harness(tmp_path / "bad", deployments=[], smoke_seq=[False])
    p_bad = _run(bad["env"])
    assert p_bad.returncode == 5, p_bad.stderr
    rep = json.loads(bad["report_file"].read_text(encoding="utf-8"))
    assert rep["status"] == "rollback_failed"
    assert rep["rolled_back"] is False


def test_dry_run_only_calls_versions_upload_dry_run(tmp_path: Path) -> None:
    h = _setup_harness(tmp_path)
    h["env"].pop("FACTORY_URL")
    h["env"].pop("HONEYCOMB_QUERY_KEY")
    p = _run(h["env"], "--dry-run")
    assert p.returncode == 0, p.stderr
    assert _read_lines(h["w_log"]) == ["versions upload --dry-run"]
    assert json.loads(h["report_file"].read_text(encoding="utf-8"))["status"] == "dry_run"


@pytest.mark.parametrize(
    ("overrides", "drop"),
    [
        ({}, ["FACTORY_URL"]),
        ({}, ["HONEYCOMB_QUERY_KEY"]),
        ({"CANARY_STAGES": "10 50"}, []),
        ({"CANARY_STAGES": "50 10 100"}, []),
        ({"CANARY_MAX_ERROR_RATE": "1.5"}, []),
        ({"CANARY_MAX_ERROR_RATE": "-0.1"}, []),
    ],
)
def test_invalid_config_exits_2_before_wrangler(tmp_path: Path, overrides: dict[str, str], drop: list[str]) -> None:
    h = _setup_harness(tmp_path)
    for k in drop:
        h["env"].pop(k, None)
    h["env"].update(overrides)
    p = _run(h["env"])
    assert p.returncode == 2
    assert _read_lines(h["w_log"]) == []
    assert json.loads(h["report_file"].read_text(encoding="utf-8"))["status"] == "invalid_config"


def test_integration_with_real_honeycomb_query_script(tmp_path: Path) -> None:
    py_exe = sys.executable
    stub_body = f"""
exec "{py_exe}" - "$@" <<'PY'
import json, sys
from pathlib import Path
from factory.schemas.target_profile import TargetProfile

args = sys.argv[1:]
prof_path = Path(args[args.index("--profile") + 1])
out_path = Path(args[args.index("--out") + 1])
agent = args[args.index("--agent") + 1]
assert agent == "canary", agent
prof = TargetProfile.model_validate(json.loads(prof_path.read_text(encoding="utf-8")))
assert prof.honeycomb.enabled is True
assert prof.honeycomb.dataset == "factory"
assert prof.honeycomb.environment == "software-factory"
out_path.write_text(json.dumps({{
    "enabled": True,
    "liveness": {{"events": 25, "min_events": 0, "passed": True, "window_minutes": 15}},
    "errors": [],
}}), encoding="utf-8")
PY
"""
    h = _setup_harness(tmp_path, real_hc_script=True, stub_python_body=stub_body)
    h["env"]["PYTHONPATH"] = str(ROOT)
    p = _run(h["env"])
    assert p.returncode == 0, p.stderr
    report = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert report["status"] == "promoted"
    assert all(s["slo"] == "pass" and s["total_events"] == 25 for s in report["stages"])


def test_deployments_list_sorts_by_created_on_both_orders(tmp_path: Path) -> None:
    older = "33333333-3333-4333-8333-333333333333"
    newest_first = [
        {"created_on": "2027-01-02T00:00:00Z", "versions": [{"version_id": PREV_ID, "percentage": 100}]},
        {"created_on": "2027-01-01T00:00:00Z", "versions": [{"version_id": older, "percentage": 100}]},
    ]
    oldest_first = list(reversed(newest_first))
    for name, deps in (("newest_first", newest_first), ("oldest_first", oldest_first)):
        h = _setup_harness(tmp_path / name, deployments=deps, smoke_seq=[False])
        p = _run(h["env"])
        assert p.returncode == 4, p.stderr
        calls = _read_lines(h["w_log"])
        assert calls[-1].startswith(f"versions deploy {PREV_ID}@100% --yes --message rollback from {NEW_ID}")
        assert json.loads(h["report_file"].read_text(encoding="utf-8"))["previous_version_id"] == PREV_ID


@pytest.mark.parametrize(
    "deployments",
    [
        [{"created_on": "2027-01-01T00:00:00Z", "versions": []}],
        [{"created_on": "2027-01-01T00:00:00Z", "versions": [{"version_id": "not-a-uuid", "percentage": 100}]}],
        [{"created_on": "2027-01-01T00:00:00Z", "versions": "not-an-array"}],
    ],
)
def test_bad_deployments_list_exits_3_without_upload_or_deploy(tmp_path: Path, deployments: list[dict[str, Any]]) -> None:
    h = _setup_harness(tmp_path, deployments=deployments)
    p = _run(h["env"])
    assert p.returncode == 3, p.stderr
    assert _read_lines(h["w_log"]) == ["deployments list --json"]
    assert json.loads(h["report_file"].read_text(encoding="utf-8"))["status"] == "upload_failed"


def test_malformed_honeycomb_boolean_fields_fail_closed(tmp_path: Path) -> None:
    for name, bad in (
        ("errors_false", {"enabled": True, "liveness": {"events": 10, "passed": True}, "errors": False}),
        ("events_false", {"enabled": True, "liveness": {"events": False, "passed": True}, "errors": []}),
        ("count_str", {"enabled": True, "liveness": {"events": 10, "passed": True}, "errors": [{"count": "x"}]}),
        ("count_false", {"enabled": True, "liveness": {"events": 10, "passed": True}, "errors": [{"count": False}]}),
        ("last_seen_num", {"enabled": True, "liveness": {"events": 10, "passed": True}, "errors": [{"count": 1, "last_seen": 123}]}),
        ("last_seen_false", {"enabled": True, "liveness": {"events": 10, "passed": True}, "errors": [{"count": 1, "last_seen": False}]}),
    ):
        h = _setup_harness(tmp_path / name, hc_seq=[bad])
        p = _run(h["env"])
        assert p.returncode == 4, p.stderr
        rep = json.loads(h["report_file"].read_text(encoding="utf-8"))
        assert rep["status"] == "rolled_back"
        assert rep["stages"][0]["slo"] == "query_error"


def test_identical_active_version_exits_0_without_deploy(tmp_path: Path) -> None:
    deps = [{"created_on": "2027-01-01T00:00:00Z", "versions": [{"version_id": NEW_ID, "percentage": 100}]}]
    h = _setup_harness(tmp_path, deployments=deps)
    p = _run(h["env"])
    assert p.returncode == 0, p.stderr
    calls = _read_lines(h["w_log"])
    assert not any(c.startswith("versions deploy") for c in calls)
    assert json.loads(h["report_file"].read_text(encoding="utf-8"))["status"] == "promoted"


def test_stage_deploy_failure_before_and_after_shift(tmp_path: Path) -> None:
    pre = _setup_harness(tmp_path / "pre", deploy_fail_match=f"{NEW_ID}@10%")
    p_pre = _run(pre["env"])
    assert p_pre.returncode == 3, p_pre.stderr
    assert json.loads(pre["report_file"].read_text(encoding="utf-8"))["status"] == "deploy_failed"
    assert not any("rollback" in c for c in _read_lines(pre["w_log"]))

    post = _setup_harness(tmp_path / "post", deploy_fail_match=f"{NEW_ID}@50%")
    p_post = _run(post["env"])
    assert p_post.returncode == 4, p_post.stderr
    rep = json.loads(post["report_file"].read_text(encoding="utf-8"))
    assert rep["status"] == "rolled_back"
    assert rep["failed_stage"] == 50


def test_slo_max_error_count_and_liveness_and_missing_last_seen(tmp_path: Path) -> None:
    hc_cnt = _hc_payload(
        events=1000,
        passed=True,
        errors=[{"signature": "tick.error|x", "count": 2, "last_seen": ""}],
    )
    h1 = _setup_harness(tmp_path / "cnt", hc_seq=[hc_cnt])
    h1["env"]["CANARY_MAX_ERROR_COUNT"] = "1"
    p1 = _run(h1["env"])
    assert p1.returncode == 4, p1.stderr
    assert "error count" in json.loads(h1["report_file"].read_text(encoding="utf-8"))["failure_reason"]

    h2 = _setup_harness(tmp_path / "live", hc_seq=[_hc_payload(events=0, passed=False, errors=[])])
    p2 = _run(h2["env"])
    assert p2.returncode == 4, p2.stderr
    assert "liveness" in json.loads(h2["report_file"].read_text(encoding="utf-8"))["failure_reason"]


def test_malformed_honeycomb_json_fails_closed_with_rollback(tmp_path: Path) -> None:
    bad = {"enabled": True, "liveness": {"events": "oops", "passed": True}, "errors": []}
    h = _setup_harness(tmp_path / "bad_type", hc_seq=[bad])
    p = _run(h["env"])
    assert p.returncode == 4, p.stderr
    rep = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert rep["status"] == "rolled_back"
    assert rep["stages"][0]["slo"] == "query_error"

    h_rc = _setup_harness(tmp_path / "bad_rc", hc_seq=[1])
    p_rc = _run(h_rc["env"])
    assert p_rc.returncode == 4, p_rc.stderr
    assert json.loads(h_rc["report_file"].read_text(encoding="utf-8"))["stages"][0]["slo"] == "query_error"


def test_honeycomb_disabled_skips_slo_and_key(tmp_path: Path) -> None:
    h = _setup_harness(tmp_path)
    h["env"].pop("HONEYCOMB_QUERY_KEY", None)
    h["env"]["CANARY_HONEYCOMB_ENABLED"] = "false"
    p = _run(h["env"])
    assert p.returncode == 0, p.stderr
    assert _read_count(h["hc_count"]) == 0
    rep = json.loads(h["report_file"].read_text(encoding="utf-8"))
    assert rep["status"] == "promoted"
    assert all(s["slo"] == "skipped" for s in rep["stages"])


def test_empty_smoke_tests_rolls_back(tmp_path: Path) -> None:
    h = _setup_harness(tmp_path)
    pw = tmp_path / "state" / "playwright"
    _write_exec(pw, 'echo \'{"suites":[]}\' > playwright-report.json\nexit 0\n')
    p = _run(h["env"])
    assert p.returncode == 4, p.stderr
    assert json.loads(h["report_file"].read_text(encoding="utf-8"))["status"] == "rolled_back"


@pytest.mark.parametrize(
    "overrides",
    [
        {"CANARY_STAGES": ""},
        {"CANARY_SMOKE_PATHS": ""},
        {"CANARY_SMOKE_PATHS": "status"},
        {"CANARY_SOAK_S": "abc"},
        {"FACTORY_URL": "ftp://factory.example"},
    ],
)
def test_extra_invalid_config_cases_exit_2(tmp_path: Path, overrides: dict[str, str]) -> None:
    h = _setup_harness(tmp_path)
    h["env"].update(overrides)
    p = _run(h["env"])
    assert p.returncode == 2
    assert _read_lines(h["w_log"]) == []
