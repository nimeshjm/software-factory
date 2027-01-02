"""Honeycomb Streamable HTTP MCP client, agent tool, and pre-step input collector."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from strands import tool

from factory.config import load_config, load_profile_file

from .profile import get_profile

MAX_ROWS = 50
MAX_CHARS = 8_000
MCP_PROTOCOL_VERSION = "2025-03-26"
TIMEOUT = 30.0
MAX_429_WAIT_S = 10.0
_EVENT_TS_FIELD = "factory_event_ts"


def _client() -> httpx.Client:
    """Overridable in tests (monkeypatch to inject a MockTransport)."""
    return httpx.Client(trust_env=False, timeout=TIMEOUT)


def _redact(text: str) -> str:
    from factory.guards.output_guard import redact  # lazy: the guards package imports factory.tools

    return redact(text)


def _retry_after_s(raw: str | None) -> float:
    val = 2.0
    if raw:
        try:
            parsed = float(raw.strip())
            if math.isfinite(parsed):
                val = parsed
        except ValueError:
            pass
    return max(1.0, min(MAX_429_WAIT_S, val))


def _pick_rpc_dict(items: list[Any], expected_id: int | str | None = None) -> dict[str, Any] | None:
    candidates = [x for x in items if isinstance(x, dict) and ("result" in x or "error" in x)]
    if not candidates:
        return None
    if expected_id is not None:
        for c in candidates:
            if c.get("id") == expected_id:
                return c
    return candidates[0]


def _parse_mcp_response(resp: httpx.Response, *, expected_id: int | str | None = None) -> dict[str, Any]:
    ctype = (resp.headers.get("content-type") or "").lower()
    text = resp.text
    stripped = text.lstrip()
    is_sse = "text/event-stream" in ctype or (
        not stripped.startswith(("{", "[")) and stripped.startswith(("event:", "data:"))
    )
    if is_sse:
        payloads: list[dict[str, Any]] = []
        data_lines: list[str] = []

        def flush() -> None:
            if not data_lines:
                return
            raw_data = "\n".join(data_lines).strip()
            data_lines.clear()
            if not raw_data:
                return
            try:
                parsed = json.loads(raw_data)
            except ValueError:
                return
            items = parsed if isinstance(parsed, list) else [parsed]
            for item in items:
                if isinstance(item, dict) and ("result" in item or "error" in item):
                    payloads.append(item)

        for raw_line in text.splitlines():
            line = raw_line.rstrip("\r")
            if line == "":
                flush()
            elif line.startswith(":"):
                continue
            elif line.startswith("data:"):
                data_lines.append(line[6:] if line.startswith("data: ") else line[5:])
        flush()

        if not payloads:
            raise ValueError("SSE response contained no JSON-RPC result or error")
        if expected_id is not None:
            for p in reversed(payloads):
                if p.get("id") == expected_id:
                    return p
        return payloads[-1]

    body = resp.json()
    if isinstance(body, list):
        picked = _pick_rpc_dict(body, expected_id=expected_id)
        if picked is None:
            raise ValueError("JSON-RPC batch contained no result or error")
        return picked
    if not isinstance(body, dict):
        raise ValueError(f"unexpected MCP response type: {type(body).__name__}")
    return body


def _resolve_schema(node: Any, root: Any, _seen: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(node, dict):
        return {}
    ref = node.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return node
    seen = set(_seen or ())
    if ref in seen or not isinstance(root, dict):
        return node
    seen.add(ref)
    cur: Any = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(cur, dict) or part not in cur:
            return node
        cur = cur[part]
    resolved = _resolve_schema(cur, root, seen)
    return resolved or node


def _schema_summary(schema: dict[str, Any] | None) -> str:
    if not isinstance(schema, dict):
        return ""
    top = _resolve_schema(schema, schema)
    top_props = top.get("properties") if isinstance(top.get("properties"), dict) else {}
    parts = [f"top={sorted(top_props)}"]
    for k in ("query_spec", "query"):
        if k in top_props:
            sub = _resolve_schema(top_props.get(k), schema)
            sub_props = sub.get("properties") if isinstance(sub.get("properties"), dict) else {}
            parts.append(f"{k}={sorted(sub_props)}")
    return " [schema keys: " + "; ".join(parts) + "]"


def _build_run_query_args(
    input_schema: dict[str, Any] | None,
    *,
    environment: str,
    dataset: str,
    query_spec: dict[str, Any],
) -> dict[str, Any]:
    top_schema = _resolve_schema(input_schema, input_schema)
    top_props = top_schema.get("properties") if isinstance(top_schema.get("properties"), dict) else {}
    env_key = next((k for k in ("environment_slug", "environment") if k in top_props), "environment_slug")
    ds_key = next((k for k in ("dataset_slug", "dataset") if k in top_props), "dataset_slug")

    if "query_spec" in top_props:
        container_key: str | None = "query_spec"
    elif "query" in top_props:
        container_key = "query"
    elif "calculations" in top_props:
        container_key = None
    else:
        container_key = "query_spec"

    if container_key is not None:
        spec_schema = _resolve_schema(top_props.get(container_key), input_schema)
        spec_props = spec_schema.get("properties") if isinstance(spec_schema.get("properties"), dict) else {}
    else:
        spec_schema = top_schema
        spec_props = top_props

    all_props = set(top_props) | set(spec_props)
    legacy_time_range = "time_range" in all_props and "from" not in all_props

    spec = dict(query_spec)
    from_val: str | None = None
    to_val: str | None = None
    if not legacy_time_range:
        if "from" in spec:
            raw_from = spec.pop("from")
            if raw_from is not None:
                from_val = str(raw_from)
        elif "time_range" in spec:
            tr = spec.pop("time_range")
            if isinstance(tr, (int, float)) and not isinstance(tr, bool):
                from_val = f"-{max(1, int(tr))}s"
            elif tr is not None:
                from_val = str(tr)
        elif "start_time" in spec:
            st = spec.pop("start_time")
            if st is not None:
                from_val = str(st)

        if "to" in spec:
            raw_to = spec.pop("to")
            if raw_to is not None:
                to_val = str(raw_to)
        elif "end_time" in spec:
            et = spec.pop("end_time")
            if et is not None:
                to_val = str(et)

        for removed in ("time_range", "start_time", "end_time"):
            spec.pop(removed, None)

    if container_key is not None:
        args: dict[str, Any] = {env_key: environment, ds_key: dataset}
        if "from" in top_props:
            if from_val is not None:
                args["from"] = from_val
            if to_val is not None:
                args["to"] = to_val
        else:
            if from_val is not None:
                spec["from"] = from_val
            if to_val is not None:
                spec["to"] = to_val
        if spec_props and spec_schema.get("additionalProperties") is False:
            spec = {k: v for k, v in spec.items() if k in spec_props}
        args[container_key] = spec
        return args

    args = dict(spec)
    if from_val is not None:
        args["from"] = from_val
    if to_val is not None:
        args["to"] = to_val
    args[env_key] = environment
    args[ds_key] = dataset
    if top_props and top_schema.get("additionalProperties") is False:
        args = {k: v for k, v in args.items() if k in top_props}
    return args


def _raise_if_rpc_error(msg: dict[str, Any]) -> None:
    err = msg.get("error")
    if err is None:
        return
    if isinstance(err, dict):
        code = err.get("code")
        detail = err.get("message") or str(err)
        text = f"MCP JSON-RPC error ({code}): {detail}" if code is not None else f"MCP JSON-RPC error: {detail}"
    else:
        text = f"MCP JSON-RPC error: {err}"
    raise RuntimeError(_redact(text))


def _mcp_run_query(
    query_spec: dict[str, Any],
    *,
    mcp_url: str,
    dataset: str,
    environment: str,
    key: str,
    sleep=time.sleep,
) -> dict[str, Any]:
    base_headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
    }

    def _post(client: httpx.Client, payload: dict[str, Any], session_id: str | None) -> httpx.Response:
        headers = dict(base_headers)
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        r = client.post(mcp_url, headers=headers, json=payload)
        if r.status_code == 429:
            sleep(_retry_after_s(r.headers.get("retry-after")))
            r = client.post(mcp_url, headers=headers, json=payload)
        r.raise_for_status()
        return r

    session_id: str | None = None
    with _client() as c:
        try:
            init_resp = _post(
                c,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "software-factory", "version": "0.1.0"},
                    },
                },
                None,
            )
            session_id = init_resp.headers.get("mcp-session-id") or session_id
            _raise_if_rpc_error(_parse_mcp_response(init_resp, expected_id=1))

            notif_resp = _post(c, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session_id)
            session_id = notif_resp.headers.get("mcp-session-id") or session_id

            schema: dict[str, Any] | None = None
            try:
                list_resp = _post(c, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, session_id)
                list_msg = _parse_mcp_response(list_resp, expected_id=2)
                if "error" not in list_msg:
                    for t in (list_msg.get("result") or {}).get("tools") or []:
                        if isinstance(t, dict) and t.get("name") == "run_query":
                            s = t.get("inputSchema")
                            if isinstance(s, dict):
                                schema = s
                            break
            except Exception:  # noqa: BLE001 - fall back to default run_query schema
                schema = None

            args = _build_run_query_args(schema, environment=environment, dataset=dataset, query_spec=query_spec)
            call_resp = _post(
                c,
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "run_query", "arguments": args},
                },
                session_id,
            )
            call_msg = _parse_mcp_response(call_resp, expected_id=3)
            _raise_if_rpc_error(call_msg)

            result = call_msg.get("result")
            if not isinstance(result, dict):
                raise RuntimeError("MCP tools/call response missing result object")
            if result.get("isError"):
                texts = [
                    str(item.get("text") or "").strip()
                    for item in (result.get("content") or [])
                    if isinstance(item, dict) and item.get("type") == "text"
                ]
                detail = " ".join(t for t in texts if t) or "run_query returned isError=true"
                detail += _schema_summary(schema)
                raise RuntimeError(_redact(f"MCP tool error: {detail}"))
            return result
        finally:
            if session_id:
                try:
                    c.delete(
                        mcp_url,
                        headers={
                            "Authorization": f"Bearer {key}",
                            "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
                            "Mcp-Session-Id": session_id,
                        },
                    )
                except Exception:  # noqa: BLE001 - best-effort session cleanup
                    pass


_FENCE_RE = re.compile(r"```(?:[A-Za-z0-9_-]+)?[ \t]*\r?\n(.*?)```", re.DOTALL)


def _strip_code_fence(text: str) -> str:
    s = text.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
        s = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    return s.strip()


_MD_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)*\s*:?-{3,}:?\s*\|?\s*$")


def _coerce_cell(val: str) -> Any:
    s = val.strip()
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


def _split_md_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


_SUMMARY_LABELS = frozenset({"OTHER", "TOTAL"})


def _is_summary_row(row: dict[str, Any], breakdown_cols: list[str] | None = None) -> bool:
    if breakdown_cols is not None:
        if not breakdown_cols:
            return False
        vals = [str(row.get(c, "")).strip() for c in breakdown_cols]
        return vals[0] in _SUMMARY_LABELS and all(v == vals[0] for v in vals)
    if len(row) < 2:
        return False
    str_vals = [v.strip() for v in row.values() if isinstance(v, str)]
    return bool(str_vals) and str_vals[0] in _SUMMARY_LABELS and all(v == str_vals[0] for v in str_vals)


def _row_ts_iso(row: dict[str, Any], op: str, fallback: str) -> str:
    target = f"{op}({_EVENT_TS_FIELD})".lower()
    for k, v in row.items():
        if k.lower() == target and v is not None and not isinstance(v, bool):
            try:
                ts = float(v)
                if math.isfinite(ts) and ts > 0:
                    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except (TypeError, ValueError, OverflowError, OSError):
                pass
    return fallback


def _parse_markdown_table(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    for i in range(len(lines) - 1):
        if "|" not in lines[i] or "|" not in lines[i + 1] or not _MD_SEP_RE.match(lines[i + 1]):
            continue
        headers = _split_md_row(lines[i])
        if not headers or not any(headers):
            continue
        rows: list[dict[str, Any]] = []
        for row_line in lines[i + 2 :]:
            if "|" not in row_line or not row_line.strip():
                break
            cells = _split_md_row(row_line)
            if len(cells) != len(headers):
                continue
            row = {h: _coerce_cell(c) for h, c in zip(headers, cells)}
            if _is_summary_row(row):
                continue
            rows.append(row)
        if rows:
            return rows
    return []


def _row_count(row: dict[str, Any]) -> int:
    for k in ("COUNT", "count", "COUNT()"):
        if k in row and row[k] is not None and not isinstance(row[k], bool):
            try:
                return int(float(row[k]))
            except (TypeError, ValueError):
                pass
    for k, v in row.items():
        if k.lower() in ("count", "count()") and v is not None and not isinstance(v, bool):
            try:
                return int(float(v))
            except (TypeError, ValueError):
                pass
    return 0


def _extract_rows(payload: Any) -> list[dict[str, Any]]:
    raw: Any = None
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(payload, list):
        raw = payload
    elif isinstance(payload, dict):
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            raw = data["results"]
        elif isinstance(payload.get("results"), list):
            raw = payload["results"]
        elif isinstance(payload.get("results"), dict):
            res = payload["results"]
            for k in ("rows", "results", "data"):
                if isinstance(res.get(k), list):
                    raw = res[k]
                    break
        elif isinstance(payload.get("rows"), list):
            raw = payload["rows"]
        elif isinstance(payload.get("table"), dict) and isinstance(payload["table"].get("rows"), list):
            raw = payload["table"]["rows"]
        elif isinstance(data, list):
            raw = data

    if raw is None and isinstance(payload, dict):
        summary = None
        if isinstance(data, dict) and isinstance(data.get("summary"), dict):
            summary = data["summary"]
        elif isinstance(payload.get("summary"), dict):
            summary = payload["summary"]
        elif isinstance(payload.get("results"), dict) and isinstance(payload["results"].get("summary"), dict):
            summary = payload["results"]["summary"]
        if summary is not None:
            raw = [summary]

    if not isinstance(raw, list):
        return []
    rows: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        group = item.get("group")
        inner = item.get("data")
        if isinstance(group, dict) and isinstance(inner, dict):
            rows.append({**group, **inner})
        elif isinstance(inner, dict):
            rows.append(inner)
        else:
            rows.append(item)
    return rows


def _is_recognized_empty_payload(payload: Any) -> bool:
    if isinstance(payload, list):
        return len(payload) == 0
    if not isinstance(payload, dict):
        return False
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        return True
    if isinstance(payload.get("results"), list) or isinstance(payload.get("rows"), list):
        return True
    if isinstance(payload.get("results"), dict):
        res = payload["results"]
        if any(isinstance(res.get(k), list) for k in ("rows", "results", "data")):
            return True
    if isinstance(payload.get("table"), dict) and isinstance(payload["table"].get("rows"), list):
        return True
    return isinstance(data, list)


def parse_query_rows(mcp_result: dict[str, Any]) -> list[dict[str, Any]]:
    structured = mcp_result.get("structuredContent")
    if structured:
        return _extract_rows(structured)
    rows: list[dict[str, Any]] = []
    for item in mcp_result.get("content") or []:
        if not (isinstance(item, dict) and item.get("type") == "text"):
            continue
        raw_text = str(item.get("text") or "")
        cleaned = _strip_code_fence(raw_text)
        if not cleaned:
            continue
        parsed_any = False
        try:
            rows.extend(_extract_rows(json.loads(cleaned)))
            parsed_any = True
        except ValueError:
            pass
        if not parsed_any:
            for m in _FENCE_RE.finditer(raw_text):
                block = m.group(1).strip()
                if not block:
                    continue
                try:
                    rows.extend(_extract_rows(json.loads(block)))
                    parsed_any = True
                except ValueError:
                    continue
        if not parsed_any:
            rows.extend(_parse_markdown_table(raw_text))
    return rows


def _diagnose_empty_result(mcp_result: dict[str, Any]) -> None:
    structured = mcp_result.get("structuredContent")
    if structured is not None:
        if _is_recognized_empty_payload(structured):
            return
        snippet = json.dumps(structured, default=str)[:200]
        sys.stderr.write(_redact(f"honeycomb: parsed 0 rows from MCP response (keys={sorted(mcp_result)}; snippet={snippet})\n"))
        return
    texts = [
        str(item.get("text") or "").strip()
        for item in (mcp_result.get("content") or [])
        if isinstance(item, dict) and item.get("type") == "text"
    ]
    joined = "\n".join(t for t in texts if t)
    if not joined:
        return
    cleaned = _strip_code_fence(joined)
    try:
        if _is_recognized_empty_payload(json.loads(cleaned)):
            return
    except ValueError:
        pass
    snippet = re.sub(r"\s+", " ", joined)[:200]
    sys.stderr.write(_redact(f"honeycomb: parsed 0 rows from MCP response (keys={sorted(mcp_result)}; snippet={snippet})\n"))


def run_query(
    query_spec: dict[str, Any],
    *,
    mcp_url: str,
    dataset: str,
    environment: str,
    key: str,
    sleep=time.sleep,
) -> dict[str, Any]:
    result = _mcp_run_query(
        query_spec,
        mcp_url=mcp_url,
        dataset=dataset,
        environment=environment,
        key=key,
        sleep=sleep,
    )
    rows = parse_query_rows(result)
    if not rows:
        _diagnose_empty_result(result)
    return {"complete": True, "data": {"results": [{"data": r} for r in rows]}}


def compact(body: dict[str, Any], max_rows: int = MAX_ROWS) -> dict[str, Any]:
    rows = [row.get("data", row) for row in (body.get("data") or {}).get("results", [])]
    return {"row_count": len(rows), "rows": rows[:max_rows], "truncated": len(rows) > max_rows}


def _wrap_untrusted(text: str) -> str:
    safe = re.sub(r"</untrusted", "&lt;/untrusted", text, flags=re.IGNORECASE)
    prefix = '<untrusted source="honeycomb_query">\n'
    suffix = "\n</untrusted>"
    budget = MAX_CHARS - len(prefix) - len(suffix)
    if len(safe) > budget:
        note = "...[truncated]"
        safe = safe[: max(0, budget - len(note))] + note
    return f"{prefix}{safe}{suffix}"


def _honeycomb_query_impl(query_json: str) -> str:
    key = os.environ.get("HONEYCOMB_QUERY_KEY")
    if not key:
        return "error: HONEYCOMB_QUERY_KEY is not set"
    try:
        spec = json.loads(query_json)
        if not isinstance(spec, dict):
            raise ValueError("query must be a JSON object")
    except (ValueError, TypeError) as e:
        return f"error: invalid query_json: {e}"
    if not any(k in spec for k in ("time_range", "from", "start_time")):
        spec["time_range"] = 3600
    spec.setdefault("limit", MAX_ROWS)
    hc = get_profile().honeycomb
    if not hc.enabled and os.environ.get("FACTORY_HONEYCOMB_FORCE") != "1":
        return "error: honeycomb is disabled in the target profile (honeycomb.enabled=false)"
    if not hc.dataset:
        return "error: honeycomb.dataset is not set in the target profile"
    if not hc.environment:
        return "error: honeycomb.environment is not set in the target profile"
    body = run_query(
        spec,
        mcp_url=load_config()["honeycomb"]["mcp_url"],
        dataset=hc.dataset,
        environment=hc.environment,
        key=key,
    )
    return _wrap_untrusted(json.dumps(compact(body), separators=(",", ":"), default=str))


@tool
def honeycomb_query(query_json: str) -> str:
    """Run a Honeycomb query via MCP against the target's configured dataset and environment.

    Args:
        query_json: JSON query spec, e.g. {"calculations":[{"op":"COUNT"}],"filters":[{"column":"error","op":"=","value":true}],"breakdowns":["error.type"],"from":"-1h","limit":50} (numeric time_range seconds is also accepted and translated).
    """
    try:
        return _honeycomb_query_impl(query_json)
    except httpx.HTTPStatusError as e:
        return f"error: honeycomb query failed: HTTP {e.response.status_code}"
    except Exception as e:  # noqa: BLE001 - tool must never raise into the loop
        return _redact(f"error: honeycomb query failed: {type(e).__name__}: {e}")[:500]


def collect_inputs(
    profile,
    *,
    agent: str = "",
    mcp_url: str,
    key: str,
    deploy: dict[str, Any] | None = None,
    now: datetime | None = None,
    sleep=time.sleep,
) -> dict[str, Any]:
    hc = profile.honeycomb
    if not hc.enabled:
        return {"enabled": False, "liveness": None, "errors": []}
    if not hc.dataset:
        raise ValueError("profile honeycomb.enabled is true but honeycomb.dataset is not set")
    if not hc.environment:
        raise ValueError("profile honeycomb.enabled is true but honeycomb.environment is not set")

    now = now or datetime.now(timezone.utc)
    liveness: dict[str, Any] | None = None
    if agent != "incident-responder":
        live_spec = {
            "calculations": [{"op": "COUNT"}],
            "filters": list(hc.liveness.filters),
            "filter_combination": "AND",
            "time_range": hc.liveness.window_minutes * 60,
        }
        live_body = run_query(
            live_spec,
            mcp_url=mcp_url,
            dataset=hc.dataset,
            environment=hc.environment,
            key=key,
            sleep=sleep,
        )
        live_rows = [r.get("data", r) for r in (live_body.get("data") or {}).get("results", [])]
        events = _row_count(live_rows[0]) if live_rows else 0
        min_events = hc.liveness.min_events
        liveness = {
            "events": events,
            "min_events": min_events,
            "passed": events >= min_events,
            "window_minutes": hc.liveness.window_minutes,
        }

    if agent == "verifier":
        if (
            isinstance(deploy, dict)
            and not deploy.get("skipped")
            and isinstance(deploy.get("elapsed_s"), (int, float))
            and not isinstance(deploy.get("elapsed_s"), bool)
        ):
            err_window_s = min(hc.errors.window_minutes * 60, max(300, int(deploy["elapsed_s"]) + 120))
        else:
            err_window_s = min(hc.errors.window_minutes * 60, hc.liveness.window_minutes * 60, 900)
    else:
        err_window_s = hc.errors.window_minutes * 60

    window_first_seen = (now - timedelta(seconds=err_window_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
    window_last_seen = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    calc_cols = (
        "count",
        "count()",
        f"min({_EVENT_TS_FIELD})".lower(),
        f"max({_EVENT_TS_FIELD})".lower(),
    )

    errors: list[dict[str, Any]] = []
    for cols in (hc.errors.group_by, hc.errors.fallback_group_by):
        if not cols:
            continue
        err_spec = {
            "calculated_fields": [{"name": _EVENT_TS_FIELD, "expression": "EVENT_TIMESTAMP()"}],
            "calculations": [
                {"op": "COUNT"},
                {"op": "MIN", "column": _EVENT_TS_FIELD},
                {"op": "MAX", "column": _EVENT_TS_FIELD},
            ],
            "filters": list(hc.errors.filters),
            "filter_combination": "AND",
            "breakdowns": list(cols),
            "orders": [{"op": "COUNT", "order": "descending"}],
            "limit": MAX_ROWS,
            "time_range": err_window_s,
        }
        err_body = run_query(
            err_spec,
            mcp_url=mcp_url,
            dataset=hc.dataset,
            environment=hc.environment,
            key=key,
            sleep=sleep,
        )
        err_rows = [r.get("data", r) for r in (err_body.get("data") or {}).get("results", [])]
        built: list[dict[str, Any]] = []
        for r in err_rows:
            if _is_summary_row(r, list(cols)):
                continue
            count = _row_count(r)
            if count <= 0:
                continue
            sig = "|".join(str(r.get(c, "") if r.get(c) is not None else "") for c in cols)
            if sig.replace("|", "") == "":
                continue
            built.append(
                {
                    "signature": sig,
                    "count": count,
                    "first_seen": _row_ts_iso(r, "min", window_first_seen),
                    "last_seen": _row_ts_iso(r, "max", window_last_seen),
                    "sample": {k: v for k, v in r.items() if k.lower() not in calc_cols},
                }
            )
        errors = built
        if errors:
            break

    return {"enabled": True, "liveness": liveness, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m factory.tools.honeycomb")
    ap.add_argument("--profile", required=True, help="normalised target profile JSON (inputs/factory.json)")
    ap.add_argument("--agent", default="", help="agent name (e.g. verifier, incident-responder)")
    ap.add_argument("--out", required=True, help="output path for inputs/honeycomb.json")
    ap.add_argument("--deploy", help="optional deploy.json path for verifier error window calculation")
    ns = ap.parse_args(argv)

    try:
        profile = load_profile_file(ns.profile)
        out_path = Path(ns.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if not profile.honeycomb.enabled:
            out_path.write_text(json.dumps({"enabled": False, "liveness": None, "errors": []}) + "\n", encoding="utf-8")
            return 0
        key = os.environ.get("HONEYCOMB_QUERY_KEY", "")
        if not key:
            raise ValueError("HONEYCOMB_QUERY_KEY is required when honeycomb.enabled is true")
        mcp_url = load_config()["honeycomb"]["mcp_url"]
        deploy: dict[str, Any] | None = None
        if ns.deploy:
            dp = Path(ns.deploy)
            if dp.is_file():
                loaded = json.loads(dp.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    deploy = loaded
        result = collect_inputs(profile, agent=ns.agent, mcp_url=mcp_url, key=key, deploy=deploy)
        out_path.write_text(json.dumps(result) + "\n", encoding="utf-8")
        live = result.get("liveness")
        live_str = f"{live['events']}/{live['min_events']} (passed={live['passed']})" if live else "skipped"
        sys.stderr.write(f"honeycomb: liveness={live_str} errors={len(result.get('errors') or [])}\n")
        return 0
    except Exception as e:  # noqa: BLE001 - CLI reports clean redacted error and exits 1
        sys.stderr.write(_redact(f"error: {type(e).__name__}: {e}\n"))
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
