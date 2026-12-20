import json
import subprocess

import httpx
import pytest

from factory import config as C
from factory.schemas import ALL_MODELS, RunResult, dump_schemas, proposal_model_for
from factory.tools import TOOL_REGISTRY, build_tools, files, honeycomb, shell


def test_resolve_overrides():
    cfg = C.load_config()
    r = C.resolve_run_spec(cfg, "builder", "research")
    assert r.tools == ["read_file", "list_files", "search_files", "fetch_url", "web_search"] and r.max_model_calls == 25
    # research runs on strong (flash-lite): 3.8 Flash and Helium/Hydrogen were overloaded too often for a 10-minute phase
    assert r.model_key == "strong" and r.model_id == "gemini-3.5-flash-lite"
    assert r.fallback_model_ids == ("gemini-3.1-flash-lite", "gemini-helium")
    assert r.paid_model_ids == ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
    # design (plan): 3.8 Flash first; the paid key walks the cheap flash-lite chain
    pl = C.resolve_run_spec(cfg, "builder", "plan")
    assert pl.model_key == "design" and pl.model_id == "gemini-3.8-flash"
    assert pl.fallback_model_ids == ("gemini-helium", "gemini-3.5-flash-lite")
    assert pl.params["thinking_config"]["thinking_level"] == "high"
    imp = C.resolve_run_spec(cfg, "builder", "implement")
    assert imp.model_key == "strong" and imp.model_id == "gemini-3.5-flash-lite"
    assert imp.fallback_model_ids == ("gemini-3.1-flash-lite", "gemini-helium")
    assert imp.params["thinking_config"]["thinking_level"] == "low"
    rev = C.resolve_run_spec(cfg, "reviewer", "review")
    assert rev.model_key == "review" and rev.model_id == "gemini-3.8-flash"
    assert rev.first_event_timeout_s == 120.0 and rev.overload_waits == 2
    assert pl.first_event_timeout_s == 120.0 and pl.overload_waits == 2
    assert "edit_file" in imp.tools and imp.limits["turns"] == 60 and imp.timeout_minutes == 40
    bf = C.resolve_run_spec(cfg, "bug-fixer", "research")
    assert "shell_in_workspace" in bf.tools
    t = C.resolve_run_spec(cfg, "triage", "triage")
    assert t.model_key == "strong" and t.model_id == "gemini-3.5-flash-lite" and t.timeout_seconds == 600
    assert t.params["thinking_config"]["thinking_level"] == "low"
    assert t.params["max_output_tokens"] == 16384
    with pytest.raises(C.ConfigError):
        C.resolve_run_spec(cfg, "triage", "plan")
    with pytest.raises(C.ConfigError):
        C.resolve_run_spec(cfg, "ghost", "x")


def test_revise_extra_phase():
    cfg = C.load_config()
    for agent in ("builder", "bug-fixer"):
        rev = C.resolve_run_spec(cfg, agent, "revise")
        imp = C.resolve_run_spec(cfg, agent, "implement")
        assert rev.tools == imp.tools and rev.limits == imp.limits
        assert rev.max_model_calls == imp.max_model_calls and rev.timeout_minutes == imp.timeout_minutes
        assert "revise" in C.agent_phases(cfg["agents"][agent])
    with pytest.raises(C.ConfigError) as e:
        C.resolve_run_spec(cfg, "builder", "nope")
    assert "phases:" in str(e.value) and "extra_phases: ['revise']" in str(e.value)
    with pytest.raises(C.ConfigError):
        C.resolve_run_spec(cfg, "triage", "revise")
    from factory.schemas import BuildProposal
    assert proposal_model_for("builder", "revise") is BuildProposal
    assert proposal_model_for("bug-fixer", "revise") is BuildProposal


def test_every_configured_tool_exists():
    cfg = C.load_config()
    for a in cfg["agents"].values():
        for t in a["tools"] + [x for o in a.get("phase_overrides", {}).values() for x in o.get("tools", [])]:
            assert t in TOOL_REGISTRY
    assert len(build_tools(["read_file"])) == 1
    with pytest.raises(KeyError):
        build_tools(["raw_shell"])


def test_schema_round_trip(tmp_path):
    cfg = C.load_config()
    for agent, a in cfg["agents"].items():
        for ph in a["phases"]:
            m = proposal_model_for(agent, ph)
            assert m.model_json_schema()
    from factory.fake_model import CANNED
    for name, data in CANNED.items():
        m = ALL_MODELS[name]
        assert m.model_validate_json(m(**data).model_dump_json()) == m(**data)
    dump_schemas(tmp_path)
    assert (tmp_path / "BuildProposal.schema.json").is_file()
    assert RunResult(run_id="1", agent="a", phase="p", success=True, stop_reason="end_turn")


def test_file_tools(ws):
    assert files.edit_file("src/a.py", "create", file_text="one\ntwo\n").startswith("created")
    assert "1\tone" in files.read_file("src/a.py")
    assert files.edit_file("src/a.py", "str_replace", old_str="two", new_str="2") == "edited src/a.py"
    assert "must match exactly once" in files.edit_file("src/a.py", "str_replace", old_str="zzz", new_str="y")
    files.edit_file("src/a.py", "insert", insert_line=1, insert_text="mid")
    assert (ws / "src/a.py").read_text() == "one\nmid\n2\n"
    assert "src/a.py" in files.list_files(".")
    assert files.search_files("mid", "src/**/*.py") == "src/a.py:2:mid"
    assert files.search_files("nothing", "**/*") == "no matches"
    assert files.read_file("../x").startswith("error:")
    assert files.edit_file("/etc/x", "create", file_text="a").startswith("error:")


def test_read_file_self_clips_at_line_boundaries(ws):
    assert files.MAX_READ_CHARS == 16_000
    lines = [f"line-{i:04d}-" + ("x" * 90) for i in range(1, 301)]
    (ws / "big.txt").write_text("\n".join(lines))
    part1 = files.read_file("big.txt")
    assert len(part1) <= 16_000
    assert "[300 lines total; continue with start_line=" in part1
    body1, marker = part1.rsplit("\n[300 lines total; continue with start_line=", 1)
    next_line = int(marker.rstrip("]"))
    # Last line in part1 is complete (ends with 90 x's) and continues cleanly at next_line
    last_num, last_text = body1.splitlines()[-1].split("\t", 1)
    assert int(last_num) == next_line - 1
    assert last_text == lines[next_line - 2]
    part2 = files.read_file("big.txt", start_line=next_line)
    assert part2.startswith(f"{next_line}\t{lines[next_line - 1]}")

    # Single huge line (> 16k) still respects MAX_READ_CHARS
    (ws / "wide.txt").write_text("Z" * 25_000)
    wide = files.read_file("wide.txt")
    assert len(wide) <= 16_000 and wide.endswith("\n[truncated]")

    # 2-line file with oversized line 1 (> 16k) preserves line-2 continuation suffix within 16k
    (ws / "wide2.txt").write_text(("Z" * 25_000) + "\nsecond line\n")
    wide2 = files.read_file("wide2.txt")
    assert len(wide2) <= 16_000
    assert wide2.endswith("\n[truncated]\n[2 lines total; continue with start_line=2]")


def test_shell_checks_commit(ws, set_prof):
    assert "exit_code=0" in shell.shell_in_workspace("echo hi") and "hi" in shell.shell_in_workspace("echo hi")
    assert str(ws.resolve()) in shell.shell_in_workspace("pwd")
    import os
    os.environ["SECRET_TEST"] = "s3"
    assert "s3" not in shell.shell_in_workspace("echo $SECRET_TEST")
    assert "timed out" in shell.shell_in_workspace("sleep 5", timeout=1)
    assert shell.run_checks() == "run_checks: no checks configured in factory.yml"
    set_prof(toolchain={"checks": [{"name": "typecheck", "run": "echo ok"},
                                   {"name": "lint", "run": "echo lint-bad; exit 3"},
                                   {"name": "test", "run": "echo never-run > ran.txt"}]})
    res = shell.run_checks()
    assert "checks: FAIL" in res and "lint: FAIL (exit 3)" in res and "lint-bad" in res
    assert "typecheck: PASS" in res and not (ws / "ran.txt").exists()
    set_prof(toolchain={"checks": [{"name": "a", "run": "true"}, {"name": "b", "run": "true"}]})
    assert shell.run_checks() == "checks: PASS\na: PASS (exit 0)\nb: PASS (exit 0)"
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    (ws / "f.txt").write_text("x")
    out = shell.git_commit("Add f (#1)")
    assert out.startswith("committed")
    body = subprocess.run(["git", "log", "-1", "--format=%B"], cwd=ws, capture_output=True, text=True).stdout
    assert "Co-Authored-By: software-factory <factory@users.noreply.github.com>" in body
    assert shell.git_commit("again") == "nothing to commit"


def _mcp_transport(
    *,
    tools=None,
    call_result=None,
    call_sse: bool = False,
    session_id: str = "sess-1",
    on_request=None,
):
    """Build a MockTransport handler implementing MCP Streamable HTTP."""
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode()) if req.content else None
        seen.append((req.method, str(req.url), dict(req.headers), body))
        if on_request:
            override = on_request(req, body, seen)
            if override is not None:
                return override
        if req.method == "DELETE":
            return httpx.Response(200)
        method = (body or {}).get("method")
        if method == "initialize":
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": session_id},
                json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": honeycomb.MCP_PROTOCOL_VERSION}},
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/list":
            tlist = [{"name": "run_query", "inputSchema": {"properties": {"environment_slug": {}, "dataset_slug": {}, "query_spec": {}}}}] if tools is None else tools
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": tlist}})
        if method == "tools/call":
            res = {"content": [{"type": "text", "text": json.dumps({"results": []})}]} if call_result is None else call_result
            rpc = {"jsonrpc": "2.0", "id": body["id"], "result": res}
            if call_sse:
                sse = f": keepalive\n\nevent: message\ndata: {json.dumps(rpc)}\n\n"
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=sse)
            return httpx.Response(200, json=rpc)
        return httpx.Response(404)

    return handler, seen


def _unwrap_hc(text: str) -> dict:
    assert text.startswith('<untrusted source="honeycomb_query">\n')
    assert text.endswith("\n</untrusted>")
    inner = text.removeprefix('<untrusted source="honeycomb_query">\n').removesuffix("\n</untrusted>")
    return json.loads(inner)


def test_honeycomb_query(monkeypatch, set_prof):
    handler, seen = _mcp_transport(
        call_result={"content": [{"type": "text", "text": json.dumps({"data": {"results": [{"data": {"COUNT": 3, "name": "x"}}]}})}]}
    )
    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setenv("HONEYCOMB_QUERY_KEY", "hcxmk_id:secret")
    monkeypatch.setenv("FACTORY_HONEYCOMB_FORCE", "1")
    set_prof(honeycomb={"enabled": True, "dataset": "my-dataset", "environment": "prod"})
    raw = honeycomb.honeycomb_query('{"calculations":[{"op":"COUNT"}]}')
    assert _unwrap_hc(raw) == {"row_count": 1, "rows": [{"COUNT": 3, "name": "x"}], "truncated": False}
    methods = [(m, (b or {}).get("method")) for m, _, _, b in seen]
    assert methods == [
        ("POST", "initialize"),
        ("POST", "notifications/initialized"),
        ("POST", "tools/list"),
        ("POST", "tools/call"),
        ("DELETE", None),
    ]
    assert seen[0][2]["authorization"] == "Bearer hcxmk_id:secret"
    assert seen[0][2]["mcp-protocol-version"] == honeycomb.MCP_PROTOCOL_VERSION
    assert seen[3][2]["mcp-session-id"] == "sess-1"
    assert seen[4][2]["mcp-session-id"] == "sess-1"
    assert seen[3][3]["params"]["arguments"]["dataset_slug"] == "my-dataset"
    assert seen[3][3]["params"]["arguments"]["environment_slug"] == "prod"
    assert honeycomb.honeycomb_query("not json").startswith("error: invalid")
    monkeypatch.delenv("HONEYCOMB_QUERY_KEY")
    assert "not set" in honeycomb.honeycomb_query("{}")


def test_run_query_signature(monkeypatch):
    handler, seen = _mcp_transport()
    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    body = honeycomb.run_query({}, mcp_url="https://hc.example/mcp", dataset="d", environment="e", key="k")
    assert body == {"complete": True, "data": {"results": []}}
    assert seen[0][1] == "https://hc.example/mcp"


def test_honeycomb_disabled_by_profile(monkeypatch, set_prof):
    monkeypatch.setenv("HONEYCOMB_QUERY_KEY", "k")
    monkeypatch.delenv("FACTORY_HONEYCOMB_FORCE", raising=False)
    assert "disabled" in honeycomb.honeycomb_query("{}")
    set_prof(honeycomb={"enabled": True})
    assert "dataset is not set" in honeycomb.honeycomb_query("{}")
    set_prof(honeycomb={"enabled": True, "dataset": "d"})
    assert honeycomb.honeycomb_query("{}") == "error: honeycomb.environment is not set in the target profile"


def test_honeycomb_mcp_sse_and_schemas(monkeypatch):
    # SSE response with multi-line data, comments, and earlier unrelated notification + matching id
    def sse_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode()) if req.content else None
        if req.method == "DELETE":
            return httpx.Response(200)
        method = (body or {}).get("method")
        if method == "initialize":
            return httpx.Response(200, headers={"Mcp-Session-Id": "s2"}, json={"jsonrpc": "2.0", "id": 1, "result": {}})
        if method == "notifications/initialized":
            return httpx.Response(200, text="")
        if method == "tools/list":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {
                        "tools": [
                            {
                                "name": "run_query",
                                "inputSchema": {"properties": {"environment": {}, "dataset": {}, "query": {}}},
                            }
                        ]
                    },
                },
            )
        if method == "tools/call":
            assert body["params"]["arguments"] == {"environment": "prod", "dataset": "ds", "query": {"limit": 5}}
            payload = {"jsonrpc": "2.0", "id": 3, "result": {"structuredContent": {"rows": [{"COUNT": 7}]}}}
            raw = json.dumps(payload)
            mid = raw.index('"result"')
            sse = (
                ": ping\n\n"
                'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{}}\n\n'
                f"event: message\ndata: {raw[:mid]}\ndata: {raw[mid:]}\n\n"
            )
            return httpx.Response(200, headers={"Content-Type": "text/event-stream; charset=utf-8"}, text=sse)
        return httpx.Response(404)

    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(sse_handler)))
    body = honeycomb.run_query({"limit": 5}, mcp_url="https://hc.example/mcp", dataset="ds", environment="prod", key="k")
    assert body == {"complete": True, "data": {"results": [{"data": {"COUNT": 7}}]}}

    # Flat schema with additionalProperties: false filters unknown keys and never lets query_spec overwrite env/ds
    flat_schema = {
        "properties": {"environment_slug": {}, "dataset": {}, "calculations": {}, "time_range": {}},
        "additionalProperties": False,
    }
    args = honeycomb._build_run_query_args(
        flat_schema,
        environment="prod",
        dataset="ds",
        query_spec={
            "calculations": [{"op": "COUNT"}],
            "time_range": 60,
            "environment_slug": "evil",
            "dataset": "evil-ds",
            "extra_ignored": 1,
        },
    )
    assert args == {"environment_slug": "prod", "dataset": "ds", "calculations": [{"op": "COUNT"}], "time_range": 60}

    # Prose before fenced JSON block in text content
    prose_rows = honeycomb.parse_query_rows(
        {"content": [{"type": "text", "text": 'Here are the rows:\n\n```json\n{"results": [{"COUNT": 9}]}\n```\nDone.'}]}
    )
    assert prose_rows == [{"COUNT": 9}]

    # Top-level from/to with nested query_spec converts time_range -> top-level from
    top_from_schema = {
        "properties": {"environment_slug": {}, "dataset_slug": {}, "from": {}, "to": {}, "query_spec": {}},
    }
    assert honeycomb._build_run_query_args(
        top_from_schema,
        environment="prod",
        dataset="ds",
        query_spec={"calculations": [{"op": "COUNT"}], "time_range": 3600, "end_time": 1723593600},
    ) == {
        "environment_slug": "prod",
        "dataset_slug": "ds",
        "from": "-3600s",
        "to": "1723593600",
        "query_spec": {"calculations": [{"op": "COUNT"}]},
    }

    # Nested $ref query_spec with from/to puts from inside query_spec
    ref_schema = {
        "$defs": {
            "QuerySpec": {
                "properties": {"calculations": {}, "from": {}, "to": {}},
                "additionalProperties": False,
            }
        },
        "properties": {
            "environment_slug": {},
            "dataset_slug": {},
            "query_spec": {"$ref": "#/$defs/QuerySpec"},
        },
    }
    assert honeycomb._build_run_query_args(
        ref_schema,
        environment="prod",
        dataset="ds",
        query_spec={"calculations": [{"op": "COUNT"}], "time_range": 900, "extra": "drop"},
    ) == {
        "environment_slug": "prod",
        "dataset_slug": "ds",
        "query_spec": {"calculations": [{"op": "COUNT"}], "from": "-900s"},
    }

    # Flat schema with from/to converts time_range and stringifies start_time/end_time
    flat_from_schema = {
        "properties": {"environment_slug": {}, "dataset_slug": {}, "calculations": {}, "from": {}, "to": {}},
        "additionalProperties": False,
    }
    assert honeycomb._build_run_query_args(
        flat_from_schema,
        environment="prod",
        dataset="ds",
        query_spec={"calculations": [{"op": "COUNT"}], "time_range": 120},
    ) == {
        "environment_slug": "prod",
        "dataset_slug": "ds",
        "calculations": [{"op": "COUNT"}],
        "from": "-120s",
    }
    assert honeycomb._build_run_query_args(
        flat_from_schema,
        environment="prod",
        dataset="ds",
        query_spec={"calculations": [{"op": "COUNT"}], "start_time": 1723590000, "end_time": 1723593600},
    ) == {
        "environment_slug": "prod",
        "dataset_slug": "ds",
        "calculations": [{"op": "COUNT"}],
        "from": "1723590000",
        "to": "1723593600",
    }

    # Direct "from": "-2h" in honeycomb_query passes through without synthesizing time_range
    direct_handler, direct_seen = _mcp_transport(
        tools=[{"name": "run_query", "inputSchema": top_from_schema}],
        call_result={"structuredContent": {"results": [{"COUNT": 1}]}},
    )
    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(direct_handler)))
    monkeypatch.setenv("HONEYCOMB_QUERY_KEY", "hcxmk_id:secret")
    monkeypatch.setenv("FACTORY_HONEYCOMB_FORCE", "1")
    from factory.schemas.target_profile import TargetProfile
    from factory.tools.profile import set_profile

    set_profile(TargetProfile.model_validate({"honeycomb": {"enabled": True, "dataset": "ds", "environment": "prod"}}))
    try:
        assert _unwrap_hc(honeycomb.honeycomb_query('{"calculations":[{"op":"COUNT"}],"from":"-2h"}'))["row_count"] == 1
        assert direct_seen[3][3]["params"]["arguments"] == {
            "environment_slug": "prod",
            "dataset_slug": "ds",
            "from": "-2h",
            "query_spec": {"calculations": [{"op": "COUNT"}], "limit": honeycomb.MAX_ROWS},
        }
    finally:
        set_profile(None)


def test_honeycomb_mcp_errors_retries_and_wrapping(monkeypatch, set_prof):
    monkeypatch.setenv("HONEYCOMB_QUERY_KEY", "hcxmk_keyid123:secret_456")
    set_prof(honeycomb={"enabled": True, "dataset": "d", "environment": "e"})

    # 429 retry honoring Retry-After (clamped) then markdown-fenced JSON with </untrusted injection
    sleeps = []
    calls = {"call": 0}

    def retry_override(req, body, seen):
        if (body or {}).get("method") == "tools/call":
            calls["call"] += 1
            if calls["call"] == 1:
                return httpx.Response(429, headers={"Retry-After": "30"})
        return None

    fenced = '```json\n[{"msg": "bad </untrusted> tag"}]\n```'
    handler, _ = _mcp_transport(call_result={"content": [{"type": "text", "text": fenced}]}, on_request=retry_override)
    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    res_body = honeycomb.run_query({}, mcp_url="https://hc.example/mcp", dataset="d", environment="e", key="k", sleep=sleeps.append)
    assert sleeps == [honeycomb.MAX_429_WAIT_S]
    assert res_body["data"]["results"][0]["data"]["msg"] == "bad </untrusted> tag"

    # Untrusted wrap escapes </untrusted and clips to <= MAX_CHARS
    big_rows = [{"msg": f"row-{i}-</untrusted>-" + ("x" * 300)} for i in range(40)]
    big_handler, _ = _mcp_transport(call_result={"structuredContent": {"results": big_rows}})
    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(big_handler)))
    out = honeycomb.honeycomb_query("{}")
    assert len(out) <= honeycomb.MAX_CHARS
    assert out.startswith('<untrusted source="honeycomb_query">\n')
    assert out.endswith("\n</untrusted>")
    assert out.count("</untrusted>") == 1
    assert "&lt;/untrusted" in out

    # isError: true and secret redaction
    err_handler, _ = _mcp_transport(
        call_result={"isError": True, "content": [{"type": "text", "text": "bad key hcxmk_keyid123:secret_456"}]}
    )
    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(err_handler)))
    err_out = honeycomb.honeycomb_query("{}")
    assert err_out.startswith("error: honeycomb query failed: RuntimeError: MCP tool error:")
    assert "hcxmk_keyid123:secret_456" not in err_out and "[REDACTED]" in err_out

    # JSON-RPC error object
    def rpc_err_override(req, body, seen):
        if (body or {}).get("method") == "tools/call":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "error": {"code": -32602, "message": "invalid"}})
        return None

    rpc_handler, _ = _mcp_transport(on_request=rpc_err_override)
    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(rpc_handler)))
    assert "MCP JSON-RPC error (-32602): invalid" in honeycomb.honeycomb_query("{}")

    # HTTP 401 failure
    def auth_err(req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="Unauthorized")

    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(auth_err)))
    assert honeycomb.honeycomb_query("{}") == "error: honeycomb query failed: HTTP 401"

    # Non-string query_json (None and dict) never raises
    assert honeycomb.honeycomb_query(None).startswith("error: invalid query_json:")  # type: ignore[arg-type]
    assert honeycomb.honeycomb_query({}).startswith("error: invalid query_json:")  # type: ignore[arg-type]

    # FACTORY_HONEYCOMB_FORCE=1 overrides honeycomb.enabled=False
    set_prof(honeycomb={"enabled": False, "dataset": "d", "environment": "e"})
    monkeypatch.setenv("FACTORY_HONEYCOMB_FORCE", "1")
    force_handler, _ = _mcp_transport(call_result={"structuredContent": {"results": [{"COUNT": 2}]}})
    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(force_handler)))
    assert _unwrap_hc(honeycomb.honeycomb_query("{}")) == {"row_count": 1, "rows": [{"COUNT": 2}], "truncated": False}
    monkeypatch.delenv("FACTORY_HONEYCOMB_FORCE", raising=False)

    # Non-HTTPStatusError transport exception (ReadTimeout): redacts secrets and clips to 500 chars
    set_prof(honeycomb={"enabled": True, "dataset": "d", "environment": "e"})

    def timeout_err(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout with hcxmk_keyid123:secret_456 " + ("z" * 600), request=req)

    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(timeout_err)))
    timeout_out = honeycomb.honeycomb_query("{}")
    assert timeout_out.startswith("error: honeycomb query failed: ReadTimeout:")
    assert "hcxmk_keyid123:secret_456" not in timeout_out and "[REDACTED]" in timeout_out
    assert len(timeout_out) == 500


def test_honeycomb_collect_inputs_and_cli(monkeypatch, tmp_path, capsys):
    from datetime import datetime, timezone
    from factory.schemas.target_profile import TargetProfile

    # Disabled profile CLI does not require HONEYCOMB_QUERY_KEY
    prof_path = tmp_path / "factory.json"
    out_path = tmp_path / "honeycomb.json"
    prof_path.write_text(json.dumps({"honeycomb": {"enabled": False}}))
    monkeypatch.delenv("HONEYCOMB_QUERY_KEY", raising=False)
    assert honeycomb.main(["--profile", str(prof_path), "--out", str(out_path)]) == 0
    assert json.loads(out_path.read_text()) == {"enabled": False, "liveness": None, "errors": []}

    # Enabled profile CLI end-to-end against MockTransport with --agent verifier and --deploy
    enabled_prof = tmp_path / "enabled_factory.json"
    deploy_path = tmp_path / "deploy.json"
    cli_out = tmp_path / "cli_honeycomb.json"
    enabled_prof.write_text(
        json.dumps(
            {
                "honeycomb": {
                    "enabled": True,
                    "dataset": "ds",
                    "environment": "prod",
                    "liveness": {"window_minutes": 60},
                    "errors": {"window_minutes": 1440, "group_by": ["error.type"], "fallback_group_by": ["name"]},
                }
            }
        )
    )
    deploy_path.write_text(json.dumps({"elapsed_s": 250, "skipped": False}))

    # Missing HONEYCOMB_QUERY_KEY -> exit 1 with stderr error
    assert honeycomb.main(["--profile", str(enabled_prof), "--agent", "verifier", "--out", str(cli_out), "--deploy", str(deploy_path)]) == 1
    assert "HONEYCOMB_QUERY_KEY" in capsys.readouterr().err

    # Valid run against MockTransport
    cli_calls = []

    def cli_mcp(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode()) if req.content else None
        if req.method == "DELETE":
            return httpx.Response(200)
        m = (body or {}).get("method")
        if m == "initialize":
            return httpx.Response(200, headers={"Mcp-Session-Id": "cli-s"}, json={"jsonrpc": "2.0", "id": 1, "result": {}})
        if m == "notifications/initialized":
            return httpx.Response(202)
        if m == "tools/list":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 2, "result": {"tools": []}})
        if m == "tools/call":
            spec = body["params"]["arguments"]["query_spec"]
            cli_calls.append(spec)
            if "breakdowns" not in spec:
                res = {"structuredContent": {"results": [{"COUNT": 15}]}}
            else:
                res = {"structuredContent": {"results": [{"COUNT": 3, "error.type": "ValueError"}]}}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 3, "result": res})
        return httpx.Response(404)

    monkeypatch.setenv("HONEYCOMB_QUERY_KEY", "hcxmk_cli123:secret_cli")
    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(cli_mcp)))
    assert honeycomb.main(["--profile", str(enabled_prof), "--agent", "verifier", "--out", str(cli_out), "--deploy", str(deploy_path)]) == 0
    written = json.loads(cli_out.read_text())
    assert written["enabled"] is True and written["liveness"] == {
        "events": 15,
        "min_events": 1,
        "passed": True,
        "window_minutes": 60,
    }
    assert len(written["errors"]) == 1 and written["errors"][0]["signature"] == "ValueError"
    assert cli_calls[1]["from"] == "-370s" and "time_range" not in cli_calls[1]
    cli_err = capsys.readouterr().err
    assert "honeycomb: liveness=15/1 (passed=True) errors=1" in cli_err

    # Exception in main redacts secret from stderr and exits 1
    def boom_mcp(req: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom hcxmk_cli123:secret_cli")

    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(boom_mcp)))
    assert honeycomb.main(["--profile", str(enabled_prof), "--agent", "verifier", "--out", str(cli_out)]) == 1
    err_txt = capsys.readouterr().err
    assert "hcxmk_cli123:secret_cli" not in err_txt and "[REDACTED]" in err_txt

    # Verifier with deploy elapsed_s + fallback_group_by
    prof = TargetProfile.model_validate(
        {
            "honeycomb": {
                "enabled": True,
                "dataset": "ds",
                "environment": "prod",
                "liveness": {"window_minutes": 60},
                "errors": {"window_minutes": 1440, "group_by": ["error.type"], "fallback_group_by": ["name"]},
            }
        }
    )
    queries = []

    def fake_run_query(spec, **kwargs):
        queries.append(spec)
        if "breakdowns" not in spec:
            return {"complete": True, "data": {"results": [{"data": {"COUNT": 12}}]}}
        if spec["breakdowns"] == ["error.type"]:
            return {"complete": True, "data": {"results": [{"data": {"COUNT": 1, "error.type": None}}]}}
        return {"complete": True, "data": {"results": [{"data": {"COUNT": 4, "name": "boom"}}]}}

    monkeypatch.setattr(honeycomb, "run_query", fake_run_query)
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    res = honeycomb.collect_inputs(
        prof, agent="verifier", mcp_url="https://hc.example/mcp", key="k", deploy={"elapsed_s": 250}, now=now
    )
    assert res["liveness"] == {"events": 12, "min_events": 1, "passed": True, "window_minutes": 60}
    assert queries[1]["time_range"] == 370
    assert res["errors"] == [
        {
            "signature": "boom",
            "count": 4,
            "first_seen": "2026-12-01T11:53:50Z",
            "last_seen": "2026-12-01T12:00:00Z",
            "sample": {"name": "boom"},
        }
    ]

    # incident-responder skips liveness and uses errors.window_minutes
    queries.clear()
    inc = honeycomb.collect_inputs(prof, agent="incident-responder", mcp_url="https://hc.example/mcp", key="k", now=now)
    assert inc["liveness"] is None
    assert queries[0]["time_range"] == 1440 * 60


def test_honeycomb_row_parsing_compact_and_fallbacks(monkeypatch, capsys):
    # group + data merge, nested results.rows, and summary fallback
    assert honeycomb._extract_rows(
        {"data": {"results": [{"group": {"http.route": "/api"}, "data": {"COUNT": 5}}]}}
    ) == [{"http.route": "/api", "COUNT": 5}]
    assert honeycomb._extract_rows({"results": {"rows": [{"count": 8, "name": "job"}]}}) == [
        {"count": 8, "name": "job"}
    ]
    assert honeycomb._extract_rows({"data": {"summary": {"data": {"COUNT()": 42}}}}) == [{"COUNT()": 42}]

    # Markdown table fallback & _row_count variants
    md = "Query results:\n\n| error.type | COUNT() |\n| --- | ---: |\n| ValueError | 7 |\n"
    rows = honeycomb.parse_query_rows({"content": [{"type": "text", "text": md}]})
    assert rows == [{"error.type": "ValueError", "COUNT()": 7}]
    assert honeycomb._row_count(rows[0]) == 7
    assert honeycomb._row_count({"count": "11"}) == 11
    assert honeycomb._row_count({"COUNT": True}) == 0

    # compact() truncation above MAX_ROWS (50)
    many = [{"data": {"i": i}} for i in range(60)]
    compacted = honeycomb.compact({"data": {"results": many}})
    assert compacted["row_count"] == 60
    assert len(compacted["rows"]) == honeycomb.MAX_ROWS
    assert compacted["truncated"] is True

    # JSON-RPC batch list response & tools/list failure falling back to default schema + unrecognized empty diagnostic
    def batch_and_list_fail(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode()) if req.content else None
        if req.method == "DELETE":
            return httpx.Response(200)
        m = (body or {}).get("method")
        if m == "initialize":
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": "b1"},
                json=[{"jsonrpc": "2.0", "id": 1, "result": {}}],
            )
        if m == "notifications/initialized":
            return httpx.Response(202)
        if m == "tools/list":
            return httpx.Response(500, text="tools/list broken")
        if m == "tools/call":
            assert body["params"]["arguments"] == {
                "environment_slug": "e",
                "dataset_slug": "d",
                "query_spec": {"from": "-60s"},
            }
            return httpx.Response(
                200,
                json=[
                    {"jsonrpc": "2.0", "method": "notifications/progress"},
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "result": {"content": [{"type": "text", "text": "unexpected prose secret hcxmk_abc:xyz"}]},
                    },
                ],
            )
        return httpx.Response(404)

    monkeypatch.setattr(honeycomb, "_client", lambda: httpx.Client(transport=httpx.MockTransport(batch_and_list_fail)))
    res = honeycomb.run_query({"time_range": 60}, mcp_url="https://hc.example/mcp", dataset="d", environment="e", key="k")
    assert res == {"complete": True, "data": {"results": []}}
    diag = capsys.readouterr().err
    assert "parsed 0 rows from MCP response" in diag
    assert "hcxmk_abc:xyz" not in diag and "[REDACTED]" in diag

    md_1col = "# Results\n| COUNT |\n| --- |\n| 294 |\n| 0 |\n| 294 |\n\n# Time Series\n| TIME | COUNT |\n| --- | --- |\n| t1 | 10 |\n"
    rows_1col = honeycomb.parse_query_rows({"content": [{"type": "text", "text": md_1col}]})
    assert rows_1col[0] == {"COUNT": 294}
    assert honeycomb._row_count(rows_1col[0]) == 294

    md_hr = "# Results\n| COUNT |\n| --- |\n| 0 |\n---\nMetadata: elapsed_str: 40ms\n"
    assert honeycomb.parse_query_rows({"content": [{"type": "text", "text": md_hr}]}) == [{"COUNT": 0}]

    md_summary = (
        "# Results\n"
        "| COUNT | MIN(event_ts) | MAX(event_ts) | exception.slug |\n"
        "| --- | --- | --- | --- |\n"
        "| 1 | 1796958058.53 | 1796958058.53 | cron-tick-error |\n"
        "| 0 | 0 | 0 | OTHER |\n"
        "| 1 | 1796958058.53 | 1796958058.53 | TOTAL |\n"
    )
    assert honeycomb.parse_query_rows({"content": [{"type": "text", "text": md_summary}]}) == [
        {
            "COUNT": 1,
            "MIN(event_ts)": 1796958058.53,
            "MAX(event_ts)": 1796958058.53,
            "exception.slug": "cron-tick-error",
        }
    ]


def test_skip_dirs_extended_by_profile(ws, set_prof):
    for d in ("node_modules", "build", "gen", "src"):
        (ws / d).mkdir()
        (ws / d / "f.txt").write_text("needle")
    out = files.list_files(".")
    assert "src/f.txt" in out and "gen/f.txt" in out and "node_modules" not in out and "build/" not in out
    set_prof(toolchain={"ignore_dirs": ["gen"]})
    assert "gen/f.txt" not in files.list_files(".") and "gen/f.txt" not in files.search_files("needle")


def test_web_tools_registered_for_builder_and_bug_fixer():
    from factory.schemas.models import BuildProposal

    raw_cfg = C.load_config()
    cfg = raw_cfg["agents"]
    assert "fetch_url" in TOOL_REGISTRY
    assert "web_search" in TOOL_REGISTRY
    for name in ("builder", "bug-fixer"):
        for t in ("fetch_url", "web_search"):
            assert t not in cfg[name]["tools"]
            assert t in cfg[name]["phase_overrides"]["research"]["tools"]
            assert t not in cfg[name]["phase_overrides"]["plan"]["tools"]
            assert t in C.resolve_run_spec(raw_cfg, name, "research").tools
            assert t not in C.resolve_run_spec(raw_cfg, name, "plan").tools
            assert t not in C.resolve_run_spec(raw_cfg, name, "implement").tools
            assert t not in C.resolve_run_spec(raw_cfg, name, "revise").tools
            spike_impl = C.apply_spike_model(raw_cfg, C.resolve_run_spec(raw_cfg, name, "implement"), ["spike"])
            if name == "builder":
                assert t in spike_impl.tools
            else:
                assert t not in spike_impl.tools
            assert t not in C.apply_spike_model(raw_cfg, C.resolve_run_spec(raw_cfg, name, "plan"), ["spike"]).tools
            assert t not in C.apply_spike_model(raw_cfg, C.resolve_run_spec(raw_cfg, name, "revise"), ["spike"]).tools
    assert not any(t in (a.get("tools", []) + [x for o in a.get("phase_overrides", {}).values()
                                                for x in o.get("tools", [])])
                   for t in ("fetch_url", "web_search") for n, a in cfg.items() if n not in ("builder", "bug-fixer"))
    assert "spike" in raw_cfg["labels"]["other"]
    assert BuildProposal(branch="b", title="t", body="b", checks_passed=True).findings_md is None


def test_prompt_stats_public_sizing_helpers():
    from factory.guards.prompt_stats import estimate_tokens, measure_fixed_prompt

    assert estimate_tokens(0) == 0
    assert estimate_tokens(1) == 1
    assert estimate_tokens(8) == 2
    sizes = measure_fixed_prompt("sys" * 4, [{"name": "read_file"}], "task" * 3)
    assert sizes["system_tokens"] == 3
    assert sizes["task_tokens"] == 3
    assert sizes["tools_tokens"] > 0
    assert sizes["total_tokens"] == sizes["system_tokens"] + sizes["tools_tokens"] + sizes["task_tokens"]
