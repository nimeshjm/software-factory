"""Tests for Honeycomb MCP input collection (factory.tools.honeycomb.collect_inputs) and scripts/honeycomb-query.sh."""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from factory.schemas.target_profile import Errors, HoneycombProfile, Liveness, TargetProfile
from factory.tools import honeycomb

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "honeycomb-query.sh"


def _profile(
    *,
    enabled: bool = True,
    dataset: str | None = "my-app",
    environment: str | None = "production",
    liveness_window: int = 120,
    liveness_filters: list[dict[str, Any]] | None = None,
    errors_window: int = 1440,
    errors_filters: list[dict[str, Any]] | None = None,
    group_by: list[str] | None = None,
    fallback_group_by: list[str] | None = None,
) -> TargetProfile:
    return TargetProfile(
        honeycomb=HoneycombProfile(
            enabled=enabled,
            dataset=dataset,
            environment=environment,
            liveness=Liveness(
                filters=liveness_filters if liveness_filters is not None else [],
                window_minutes=liveness_window,
            ),
            errors=Errors(
                filters=errors_filters if errors_filters is not None else [{"column": "error", "op": "=", "value": True}],
                window_minutes=errors_window,
                group_by=group_by if group_by is not None else ["error.type", "name"],
                fallback_group_by=fallback_group_by if fallback_group_by is not None else ["http.route"],
            ),
        )
    )


def _call_collect(
    monkeypatch: pytest.MonkeyPatch,
    profile: TargetProfile,
    *,
    agent: str,
    deploy: dict[str, Any] | None = None,
    key: str = "hcaik_test_id:secret",
    mcp_url: str = "https://mcp.example/mcp",
) -> dict[str, Any]:
    monkeypatch.setenv("HONEYCOMB_QUERY_KEY", key)
    params = inspect.signature(honeycomb.collect_inputs).parameters
    kwargs: dict[str, Any] = {}
    if "agent" in params:
        kwargs["agent"] = agent
    if "deploy" in params:
        kwargs["deploy"] = deploy
    if "key" in params:
        kwargs["key"] = key
    if "mcp_url" in params:
        kwargs["mcp_url"] = mcp_url
    return honeycomb.collect_inputs(profile, **kwargs)


def _mcp_response(rows: list[dict[str, Any]]) -> Any:
    ret_ann = str(inspect.signature(honeycomb.run_query).return_annotation).lower()
    if ret_ann.startswith("list"):
        return rows
    return {"results": rows, "data": {"results": [{"data": r} for r in rows]}}


# ---------------------------------------------------------------------------
# Unit tests for factory.tools.honeycomb.collect_inputs
# ---------------------------------------------------------------------------


def test_collect_inputs_disabled_does_not_call_client(monkeypatch):
    def boom():
        raise AssertionError("_client must not be called when honeycomb.enabled is False")

    monkeypatch.setattr(honeycomb, "_client", boom)
    res = _call_collect(monkeypatch, _profile(enabled=False), agent="verifier")
    assert res == {"enabled": False, "liveness": None, "errors": []}


@pytest.mark.parametrize(
    ("dataset", "environment"),
    [
        (None, "production"),
        ("", "production"),
        ("my-app", None),
        ("my-app", ""),
    ],
)
def test_collect_inputs_missing_dataset_or_environment_raises(monkeypatch, dataset, environment):
    def boom():
        raise AssertionError("_client must not be called when dataset/environment is missing")

    monkeypatch.setattr(honeycomb, "_client", boom)
    prof = _profile(enabled=True, dataset=dataset, environment=environment)
    with pytest.raises(ValueError):
        _call_collect(monkeypatch, prof, agent="verifier")


def test_collect_inputs_verifier_runs_liveness_and_post_deploy_errors(monkeypatch):
    seen: list[dict[str, Any]] = []

    def fake_run_query(*args: Any, **kwargs: Any) -> Any:
        spec = args[0] if args else kwargs["query_spec"]
        seen.append(spec)
        if "breakdowns" in spec:
            return _mcp_response([{"COUNT": 4, "error.type": "TimeoutError", "name": "POST /pay"}])
        return _mcp_response([{"COUNT": 17}])

    monkeypatch.setattr(honeycomb, "run_query", fake_run_query)
    prof = _profile(liveness_window=120, errors_window=1440, liveness_filters=[{"column": "service", "op": "=", "value": "web"}])
    res = _call_collect(
        monkeypatch,
        prof,
        agent="verifier",
        deploy={"skipped": False, "elapsed_s": 100},
    )

    assert res["enabled"] is True
    assert res["liveness"] == {"events": 17, "min_events": 1, "passed": True, "window_minutes": 120}
    assert len(res["errors"]) == 1
    assert res["errors"][0]["signature"] == "TimeoutError|POST /pay"
    assert res["errors"][0]["count"] == 4
    assert "COUNT" not in res["errors"][0]["sample"]

    assert len(seen) == 2
    live_spec, err_spec = seen
    assert live_spec["time_range"] == 120 * 60
    assert live_spec["filters"] == [{"column": "service", "op": "=", "value": "web"}]
    assert "breakdowns" not in live_spec and "breaks" not in live_spec
    # min(1440 * 60, max(300, 100 + 120)) == 300
    assert err_spec["time_range"] == 300
    assert err_spec["breakdowns"] == ["error.type", "name"]
    assert "breaks" not in err_spec


def test_collect_inputs_verifier_deploy_elapsed_and_window_cap(monkeypatch):
    seen: list[dict[str, Any]] = []

    def fake_run_query(*args: Any, **kwargs: Any) -> Any:
        spec = args[0] if args else kwargs["query_spec"]
        seen.append(spec)
        return _mcp_response([])

    monkeypatch.setattr(honeycomb, "run_query", fake_run_query)

    # elapsed_s=500 -> max(300, 500 + 120) = 620
    _call_collect(monkeypatch, _profile(errors_window=1440), agent="verifier", deploy={"skipped": False, "elapsed_s": 500})
    assert seen[-1]["time_range"] == 620

    # errors_window=4 (240s) caps max(300, 220)=300 down to 240
    _call_collect(monkeypatch, _profile(errors_window=4), agent="verifier", deploy={"skipped": False, "elapsed_s": 100})
    assert seen[-1]["time_range"] == 240


@pytest.mark.parametrize("deploy", [{"skipped": True}, None])
def test_collect_inputs_verifier_skipped_or_missing_deploy_uses_fallback_window(monkeypatch, deploy):
    seen: list[dict[str, Any]] = []

    def fake_run_query(*args: Any, **kwargs: Any) -> Any:
        spec = args[0] if args else kwargs["query_spec"]
        seen.append(spec)
        return _mcp_response([])

    monkeypatch.setattr(honeycomb, "run_query", fake_run_query)

    # min(1440*60, 120*60, 900) == 900
    _call_collect(monkeypatch, _profile(liveness_window=120, errors_window=1440), agent="verifier", deploy=deploy)
    assert seen[-1]["time_range"] == 900

    # min(1440*60, 10*60, 900) == 600
    _call_collect(monkeypatch, _profile(liveness_window=10, errors_window=1440), agent="verifier", deploy=deploy)
    assert seen[-1]["time_range"] == 600


def test_collect_inputs_incident_responder_skips_liveness_and_uses_breakdowns(monkeypatch):
    seen: list[dict[str, Any]] = []

    def fake_run_query(*args: Any, **kwargs: Any) -> Any:
        spec = args[0] if args else kwargs["query_spec"]
        seen.append(spec)
        return _mcp_response([
            {"COUNT": 9, "error.type": "KeyError", "name": "worker.sync", "http.status_code": 500},
            {"COUNT": 2, "error.type": "", "name": ""},
        ])

    monkeypatch.setattr(honeycomb, "run_query", fake_run_query)
    res = _call_collect(monkeypatch, _profile(errors_window=1440), agent="incident-responder")

    assert res["enabled"] is True
    assert res["liveness"] is None
    assert len(res["errors"]) == 1
    err = res["errors"][0]
    assert err["signature"] == "KeyError|worker.sync"
    assert err["count"] == 9
    assert isinstance(err["first_seen"], str) and err["first_seen"]
    assert isinstance(err["last_seen"], str) and err["last_seen"]
    assert err["sample"] == {"error.type": "KeyError", "name": "worker.sync", "http.status_code": 500}

    assert len(seen) == 1
    spec = seen[0]
    assert spec["time_range"] == 1440 * 60
    assert spec["breakdowns"] == ["error.type", "name"]
    assert "breaks" not in spec


def test_collect_inputs_incident_responder_falls_back_when_group_by_empty_signatures(monkeypatch):
    seen: list[dict[str, Any]] = []

    def fake_run_query(*args: Any, **kwargs: Any) -> Any:
        spec = args[0] if args else kwargs["query_spec"]
        seen.append(spec)
        if spec["breakdowns"] == ["error.type", "name"]:
            # Values missing -> empty signature after stripping '|' -> triggers fallback.
            return _mcp_response([{"COUNT": 3, "error.type": None, "name": ""}])
        return _mcp_response([{"COUNT": 6, "http.route": "/api/items"}])

    monkeypatch.setattr(honeycomb, "run_query", fake_run_query)
    res = _call_collect(
        monkeypatch,
        _profile(group_by=["error.type", "name"], fallback_group_by=["http.route"]),
        agent="incident-responder",
    )

    assert len(seen) == 2
    assert seen[0]["breakdowns"] == ["error.type", "name"]
    assert seen[1]["breakdowns"] == ["http.route"]
    assert [e["signature"] for e in res["errors"]] == ["/api/items"]
    assert res["errors"][0]["count"] == 6


def test_collect_inputs_incident_responder_skips_empty_group_by_lists(monkeypatch):
    seen: list[dict[str, Any]] = []

    def fake_run_query(*args: Any, **kwargs: Any) -> Any:
        spec = args[0] if args else kwargs["query_spec"]
        seen.append(spec)
        return _mcp_response([{"COUNT": 2, "http.route": "/health"}])

    monkeypatch.setattr(honeycomb, "run_query", fake_run_query)
    res = _call_collect(
        monkeypatch,
        _profile(group_by=[], fallback_group_by=["http.route"]),
        agent="incident-responder",
    )
    assert len(seen) == 1
    assert seen[0]["breakdowns"] == ["http.route"]
    assert [e["signature"] for e in res["errors"]] == ["/health"]

    seen.clear()
    res_none = _call_collect(
        monkeypatch,
        _profile(group_by=[], fallback_group_by=[]),
        agent="incident-responder",
    )
    assert seen == []
    assert res_none == {"enabled": True, "liveness": None, "errors": []}


def test_collect_inputs_filters_summary_and_zero_rows_and_extracts_timestamps(monkeypatch):
    from datetime import datetime, timezone

    seen: list[dict[str, Any]] = []

    ts_field = honeycomb._EVENT_TS_FIELD
    min_col = f"MIN({ts_field})"
    max_col = f"MAX({ts_field})"

    def fake_run_query(*args: Any, **kwargs: Any) -> Any:
        spec = args[0] if args else kwargs["query_spec"]
        seen.append(spec)
        if spec["breakdowns"] == ["exception.slug"]:
            # Primary yields only OTHER/TOTAL and zero-count rows -> triggers fallback.
            return _mcp_response([
                {"COUNT": 0, min_col: 0, max_col: 0, "exception.slug": "OTHER"},
                {"COUNT": 0, min_col: 0, max_col: 0, "exception.slug": "TOTAL"},
                {"COUNT": 0, min_col: 0, max_col: 0, "exception.slug": "stale"},
            ])
        return _mcp_response([
            {
                "COUNT": 2,
                min_col: 1796958058.53,
                max_col: 1797174058.56,
                "error.type": "Error",
                "name": "scheduled",
            },
            {"COUNT": 0, min_col: 0, max_col: 0, "error.type": "OTHER", "name": "OTHER"},
            {"COUNT": 2, min_col: 1796958058.53, max_col: 1797174058.56, "error.type": "TOTAL", "name": "TOTAL"},
            {"COUNT": 0, min_col: 0, max_col: 0, "error.type": "ZeroErr", "name": "zero"},
        ])

    monkeypatch.setattr(honeycomb, "run_query", fake_run_query)
    now = datetime(2026, 12, 16, 6, 0, 0, tzinfo=timezone.utc)
    res = honeycomb.collect_inputs(
        _profile(group_by=["exception.slug"], fallback_group_by=["error.type", "name"]),
        agent="incident-responder",
        mcp_url="https://hc.example/mcp",
        key="k",
        now=now,
    )
    assert len(seen) == 2
    assert seen[0]["calculated_fields"] == [{"name": ts_field, "expression": "EVENT_TIMESTAMP()"}]
    assert seen[0]["calculations"] == [
        {"op": "COUNT"},
        {"op": "MIN", "column": ts_field},
        {"op": "MAX", "column": ts_field},
    ]
    assert len(res["errors"]) == 1
    err = res["errors"][0]
    assert err["signature"] == "Error|scheduled"
    assert err["count"] == 2
    assert err["first_seen"] == "2026-12-11T03:00:58Z"
    assert err["last_seen"] == "2026-12-13T15:00:58Z"
    assert err["sample"] == {"error.type": "Error", "name": "scheduled"}


def test_event_ts_calculated_field_does_not_collide_with_derived_columns():
    derived_path = ROOT / "docs" / "honeycomb" / "derived_columns.json"
    cols = json.loads(derived_path.read_text())
    aliases = {c["alias"] for c in cols}
    assert honeycomb._EVENT_TS_FIELD != "event_ts"
    assert honeycomb._EVENT_TS_FIELD not in aliases


def test_collect_inputs_liveness_passed_flag(monkeypatch):
    def zero_run_query(*args: Any, **kwargs: Any) -> Any:
        return _mcp_response([])

    monkeypatch.setattr(honeycomb, "run_query", zero_run_query)
    res_zero = _call_collect(monkeypatch, _profile(liveness_window=120), agent="verifier", deploy={"skipped": True})
    assert res_zero["liveness"] == {"events": 0, "min_events": 1, "passed": False, "window_minutes": 120}

    prof_two = _profile(liveness_window=120)
    prof_two.honeycomb.liveness.min_events = 2
    monkeypatch.setattr(honeycomb, "run_query", lambda *a, **kw: _mcp_response([{"COUNT()": 2}]))
    res_two = _call_collect(monkeypatch, prof_two, agent="verifier", deploy={"skipped": True})
    assert res_two["liveness"] == {"events": 2, "min_events": 2, "passed": True, "window_minutes": 120}


# ---------------------------------------------------------------------------
# Subprocess tests for scripts/honeycomb-query.sh
# ---------------------------------------------------------------------------


def _run_script(
    tmp_path: Path,
    *,
    profile: dict[str, Any],
    agent: str = "verifier",
    key: str | None = "hcaik_test_id:secret",
    deploy: dict[str, Any] | None = None,
    stub_code: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    inputs_dir = tmp_path / "inputs"
    out_dir = tmp_path / "out"
    inputs_dir.mkdir(exist_ok=True)
    out_dir.mkdir(exist_ok=True)
    (inputs_dir / "factory.json").write_text(json.dumps(profile))
    if deploy is not None:
        (inputs_dir / "deploy.json").write_text(json.dumps(deploy))

    argv_log = tmp_path / "argv.json"
    env = {k: v for k, v in os.environ.items() if k not in ("HONEYCOMB_QUERY_KEY", "FACTORY_PYTHON")}
    env.update(
        {
            "CONFIG": str(ROOT / "factory.config.json"),
            "INPUTS_DIR": str(inputs_dir),
            "OUT_DIR": str(out_dir),
            "AGENT": agent,
            "STUB_ARGV_LOG": str(argv_log),
        }
    )
    if key is not None:
        env["HONEYCOMB_QUERY_KEY"] = key

    if stub_code is not None:
        stub = tmp_path / "fake_python.py"
        stub.write_text(f"#!{sys.executable}\n{stub_code}")
        stub.chmod(0o755)
        env["FACTORY_PYTHON"] = str(stub)

    proc = subprocess.run([str(SCRIPT)], cwd=ROOT, env=env, capture_output=True, text=True)
    return proc, inputs_dir / "honeycomb.json", argv_log


def test_script_disabled_skips_key_and_writes_disabled_json(tmp_path):
    proc, out_file, _ = _run_script(
        tmp_path,
        profile={"honeycomb": {"enabled": False}},
        key=None,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(out_file.read_text()) == {"enabled": False, "liveness": None, "errors": []}


def test_script_enabled_without_key_fails(tmp_path):
    proc, out_file, _ = _run_script(
        tmp_path,
        profile={"honeycomb": {"enabled": True, "dataset": "app", "environment": "production"}},
        key=None,
    )
    assert proc.returncode != 0
    assert "HONEYCOMB_QUERY_KEY" in proc.stderr
    assert not out_file.exists()


@pytest.mark.parametrize(
    "honeycomb_cfg",
    [
        {"enabled": True, "environment": "production"},
        {"enabled": True, "dataset": "app"},
        {"enabled": True, "dataset": "app", "environment": ""},
    ],
)
def test_script_enabled_missing_dataset_or_environment_dies(tmp_path, honeycomb_cfg):
    proc, _, _ = _run_script(tmp_path, profile={"honeycomb": honeycomb_cfg})
    assert proc.returncode != 0


def test_script_verifier_python_failure_writes_error_marker_and_exits_zero(tmp_path):
    failing_stub = (
        "import os, json, sys\n"
        "open(os.environ['STUB_ARGV_LOG'], 'w').write(json.dumps(sys.argv[1:]))\n"
        "sys.stderr.write('boom\\n')\n"
        "sys.exit(1)\n"
    )
    proc, out_file, argv_log = _run_script(
        tmp_path,
        profile={"honeycomb": {"enabled": True, "dataset": "app", "environment": "production"}},
        agent="verifier",
        key="hcaik_super_secret_value",
        stub_code=failing_stub,
    )
    assert proc.returncode == 0, proc.stderr
    assert "honeycomb query failed" in proc.stderr
    assert "hcaik_super_secret_value" not in proc.stdout + proc.stderr
    assert json.loads(out_file.read_text()) == {
        "enabled": True,
        "liveness": None,
        "errors": [],
        "error": "honeycomb query failed",
    }
    argv = json.loads(argv_log.read_text())
    assert argv[:2] == ["-m", "factory.tools.honeycomb"]
    assert "--deploy" not in argv


def test_script_incident_responder_python_failure_exits_nonzero(tmp_path):
    failing_stub = "import sys\nsys.exit(1)\n"
    proc, _, _ = _run_script(
        tmp_path,
        profile={"honeycomb": {"enabled": True, "dataset": "app", "environment": "production"}},
        agent="incident-responder",
        stub_code=failing_stub,
    )
    assert proc.returncode != 0
    assert "honeycomb query failed" in proc.stderr


def test_script_with_deploy_json_passes_deploy_flag_and_writes_output(tmp_path):
    ok_stub = (
        "import argparse, json, os, sys\n"
        "open(os.environ['STUB_ARGV_LOG'], 'w').write(json.dumps(sys.argv[1:]))\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('-m')\n"
        "p.add_argument('--profile', required=True)\n"
        "p.add_argument('--agent', required=True)\n"
        "p.add_argument('--out', required=True)\n"
        "p.add_argument('--deploy')\n"
        "a = p.parse_args()\n"
        "assert a.m == 'factory.tools.honeycomb'\n"
        "assert a.deploy and os.path.isfile(a.deploy)\n"
        "open(a.out, 'w').write(json.dumps({'enabled': True, 'liveness': {'events': 5, 'window_minutes': 120}, 'errors': []}))\n"
    )
    proc, out_file, argv_log = _run_script(
        tmp_path,
        profile={"honeycomb": {"enabled": True, "dataset": "app", "environment": "production"}},
        agent="verifier",
        key="hcaik_secret_do_not_echo",
        deploy={"skipped": False, "elapsed_s": 100},
        stub_code=ok_stub,
    )
    assert proc.returncode == 0, proc.stderr
    assert "hcaik_secret_do_not_echo" not in proc.stdout + proc.stderr
    assert json.loads(out_file.read_text()) == {
        "enabled": True,
        "liveness": {"events": 5, "window_minutes": 120},
        "errors": [],
    }
    argv = json.loads(argv_log.read_text())
    assert "--deploy" in argv
    assert argv[argv.index("--agent") + 1] == "verifier"
    assert argv[argv.index("--out") + 1] == str(out_file)
