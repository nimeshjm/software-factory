"""Secret-scrubbed companion artifacts (out/transcript.json, out/diff.patch)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from .guards.output_guard import redact, scan_obj
from .schemas.target_profile import TargetProfile

TRANSCRIPT_MAX_CHARS = 200_000
DIFF_MAX_CHARS = 200_000
BLOCK_TEXT_MAX_CHARS = 4_000
TOOL_RESULT_MAX_CHARS = 2_000
TOOL_INPUT_MAX_CHARS = 1_000


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return f"{text[:limit]}\n... [truncated {omitted} chars]"


def redact_obj(obj: Any, profile: TargetProfile | None = None) -> Any:
    """Recursively apply output_guard.redact() to every string leaf."""
    if isinstance(obj, str):
        return redact(obj, profile)
    if isinstance(obj, dict):
        return {k: redact_obj(v, profile) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_obj(x, profile) for x in obj]
    if isinstance(obj, tuple):
        return [redact_obj(x, profile) for x in obj]
    return obj


def _compact_block(block: Any, profile: TargetProfile | None) -> dict[str, Any]:
    if not isinstance(block, dict):
        return {"type": "other", "text": _clip(redact(str(block), profile), BLOCK_TEXT_MAX_CHARS)}
    if "text" in block and isinstance(block["text"], str):
        return {"type": "text", "text": _clip(redact(block["text"], profile), BLOCK_TEXT_MAX_CHARS)}
    if "toolUse" in block and isinstance(block["toolUse"], dict):
        tu = block["toolUse"]
        raw_input = tu.get("input")
        try:
            input_str = json.dumps(redact_obj(raw_input, profile), ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            input_str = redact(str(raw_input), profile)
        return {
            "type": "tool_use",
            "id": str(tu.get("toolUseId") or ""),
            "name": str(tu.get("name") or ""),
            "input": _clip(input_str, TOOL_INPUT_MAX_CHARS),
        }
    if "toolResult" in block and isinstance(block["toolResult"], dict):
        tr = block["toolResult"]
        parts: list[str] = []
        for item in tr.get("content") or []:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, dict) and "json" in item:
                try:
                    parts.append(json.dumps(item["json"], ensure_ascii=False))
                except (TypeError, ValueError):
                    parts.append(str(item["json"]))
            else:
                parts.append(str(item))
        joined = redact("\n".join(parts), profile)
        return {
            "type": "tool_result",
            "id": str(tr.get("toolUseId") or ""),
            "status": str(tr.get("status") or "unknown"),
            "text": _clip(joined, TOOL_RESULT_MAX_CHARS),
        }
    if "reasoningContent" in block:
        rc = block["reasoningContent"]
        size = len(json.dumps(rc, default=str)) if rc is not None else 0
        # Never persist reasoning text or thought signatures.
        return {"type": "reasoning", "chars": size}
    # Binary or unknown content blocks: record type and approximate size only.
    first_key = next(iter(block), "unknown")
    size = len(str(block.get(first_key, "")))
    return {"type": first_key, "chars": size}


def _serialized_len(doc: dict[str, Any]) -> int:
    return len(json.dumps(doc, ensure_ascii=False, separators=(",", ":")))


def serialize_transcript(doc: dict[str, Any]) -> str:
    """Serialize transcript with the same compact format used to enforce max_chars."""
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"))


def build_transcript(
    messages: list[dict[str, Any]] | None,
    *,
    run_id: str,
    agent: str,
    phase: str,
    profile: TargetProfile | None = None,
    max_chars: int = TRANSCRIPT_MAX_CHARS,
) -> dict[str, Any]:
    """Compact Strands agent.messages into a bounded, secret-scrubbed transcript dict."""
    turns: list[dict[str, Any]] = []
    for idx, msg in enumerate(messages or []):
        if not isinstance(msg, dict):
            turns.append({"turn": idx, "role": "unknown", "items": [_compact_block(msg, profile)]})
            continue
        role = str(msg.get("role") or "unknown")
        content = msg.get("content")
        items = [_compact_block(b, profile) for b in content] if isinstance(content, list) else []
        turns.append({"turn": idx, "role": role, "items": items})

    doc: dict[str, Any] = {"run_id": run_id, "agent": agent, "phase": phase, "turns": turns}
    # Double-scrub every string leaf; scan_obj neutralises @mentions without losing secret redaction.
    doc = redact_obj(doc, profile)
    doc, _ = scan_obj(doc, profile)

    if _serialized_len(doc) > max_chars:
        raw_turns = doc["turns"]
        head_n = min(2, len(raw_turns) // 2) if len(raw_turns) >= 2 else 0
        tail_n = max(0, len(raw_turns) - head_n)
        placed = False
        while head_n + tail_n > 0:
            omitted = len(raw_turns) - head_n - tail_n
            if omitted <= 0:
                if tail_n > 0:
                    tail_n -= 1
                elif head_n > 0:
                    head_n -= 1
                continue
            marker = {"turn": -1, "role": "system", "items": [{"type": "truncated", "omitted_turns": omitted}]}
            candidate = {**doc, "turns": [*raw_turns[:head_n], marker, *raw_turns[len(raw_turns) - tail_n :]]}
            if _serialized_len(candidate) <= max_chars:
                doc = candidate
                placed = True
                break
            if tail_n > head_n and tail_n > 0:
                tail_n -= 1
            elif head_n > 0:
                head_n -= 1
            elif tail_n > 0:
                tail_n -= 1
        if not placed or _serialized_len(doc) > max_chars:
            # Extreme fallback when even 1-2 turns exceed max_chars.
            doc = {
                "run_id": doc["run_id"],
                "agent": doc["agent"],
                "phase": doc["phase"],
                "turns": [{"turn": -1, "role": "system", "items": [{"type": "truncated", "omitted_turns": len(raw_turns)}]}],
            }
    return doc


def _git(workspace: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(workspace), *args],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
        check=False,
    )


def _is_git_repo(workspace: Path) -> bool:
    if not workspace.is_dir():
        return False
    r = _git(workspace, "rev-parse", "--is-inside-work-tree")
    return r.returncode == 0 and r.stdout.strip() == "true"


def capture_git_head(workspace: Path | None) -> str | None:
    """Return the 40-char HEAD SHA of workspace, or None if not a git repo / unborn HEAD."""
    if workspace is None or not _is_git_repo(workspace):
        return None
    r = _git(workspace, "rev-parse", "--verify", "--quiet", "HEAD")
    sha = r.stdout.strip()
    return sha if r.returncode == 0 and len(sha) == 40 else None


def build_diff_patch(
    workspace: Path | None,
    base_ref: str | None,
    *,
    profile: TargetProfile | None = None,
    max_chars: int = DIFF_MAX_CHARS,
) -> str | None:
    """Return a bounded, secret-scrubbed unified diff against base_ref (or HEAD), or None if not a git repo."""
    if workspace is None or not _is_git_repo(workspace):
        return None
    ref: str | None = None
    if base_ref:
        chk = _git(workspace, "rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}")
        if chk.returncode == 0:
            ref = base_ref
    if ref is None:
        chk = _git(workspace, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        if chk.returncode == 0:
            ref = "HEAD"
    if ref is None:
        return ""
    r = _git(workspace, "diff", "--no-ext-diff", "--no-textconv", ref)
    if r.returncode != 0:
        return None
    scrubbed = redact(r.stdout, profile)
    if len(scrubbed) > max_chars:
        omitted = len(scrubbed) - max_chars
        scrubbed = f"{scrubbed[:max_chars]}\n... [truncated {omitted} chars]\n"
    return scrubbed
