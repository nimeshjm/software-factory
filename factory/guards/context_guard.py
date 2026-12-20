"""ContextGuard: truncate oversized tool results, and build the context_manager config."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from strands.hooks import AfterToolCallEvent, HookProvider, HookRegistry

from .events import GuardLog

if TYPE_CHECKING:
    from strands.experimental.context_manager import ContextState

TRIM_MARKER = "chars trimmed by context_guard"
_TRIM_MARKER_RE = re.compile(r"\[\.\.\. \d+ chars trimmed by context_guard \.\.\.\]")


def truncate_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    head = max_chars // 2
    tail = max_chars - head
    omitted = len(text) - max_chars
    return f"{text[:head]}\n[... {omitted} chars truncated by context_guard ...]\n{text[-tail:]}"


def truncate_tool_result(result: Any, max_chars: int) -> tuple[Any, bool]:
    if not isinstance(result, dict) or "content" not in result:
        return result, False
    changed = False
    content = []
    for block in result["content"]:
        if isinstance(block, dict) and isinstance(block.get("text"), str) and len(block["text"]) > max_chars:
            block = {**block, "text": truncate_text(block["text"], max_chars)}
            changed = True
        content.append(block)
    return ({**result, "content": content} if changed else result), changed


# Tools that shape and clip their own result for the model (`fetch_url` keeps a JSON key tree plus as much raw
# text as fits its 20k cap; `read_file` clips at line boundaries at 16k with continue-reading line numbers).
SELF_CLIPPING_TOOLS = frozenset({"fetch_url", "read_file"})


class ContextGuard(HookProvider):
    def __init__(self, max_chars: int, log: GuardLog, exempt_tools: frozenset[str] = SELF_CLIPPING_TOOLS) -> None:
        self.max_chars = max_chars
        self.log = log
        self.exempt_tools = exempt_tools

    def register_hooks(self, registry: HookRegistry, **kwargs) -> None:  # noqa: ANN003
        registry.add_callback(AfterToolCallEvent, self.after_tool)

    def after_tool(self, event: AfterToolCallEvent) -> None:
        if event.tool_use.get("name", "") in self.exempt_tools:
            return
        new, changed = truncate_tool_result(event.result, self.max_chars)
        if changed:
            event.result = new
            self.log.record("context_guard", "tool_result_truncated", event.tool_use.get("name", ""))


class BatchTrimStrategy:
    """Prefix-cache-friendly hysteresis compaction for older tool results.

    Keeps the last ``preserve_recent`` non-exempt ``toolResult`` blocks whole and leaves history
    untouched until at least ``batch_size`` older over-threshold results accumulate, then compacts
    them in one wave so turns between waves keep a byte-identical prefix for Gemini's implicit cache.
    """

    def __init__(
        self,
        preserve_recent: int = 12,
        batch_size: int = 8,
        threshold_tokens: int = 400,
        preview_tokens: int = 150,
        exempt_tools: frozenset[str] = frozenset({"fetch_url", "web_search"}),
    ) -> None:
        self.preserve_recent = preserve_recent
        self.batch_size = batch_size
        self.threshold_tokens = threshold_tokens
        self.preview_tokens = preview_tokens
        self.exempt_tools = frozenset(exempt_tools)

    @property
    def name(self) -> str:
        """Stable strategy identifier for ContextManager logging."""
        return "factory:batch-trim"

    def _qualifies(self, text: str) -> bool:
        preview_chars = self.preview_tokens * 4
        return len(text) > self.threshold_tokens * 4 and len(text) > preview_chars and _TRIM_MARKER_RE.search(text) is None

    def _preview(self, text: str) -> str:
        preview_chars = self.preview_tokens * 4
        head = (preview_chars * 60) // 100
        tail = preview_chars - head
        omitted = len(text) - preview_chars
        tail_part = text[-tail:] if tail > 0 else ""
        return f"{text[:head]}\n[... {omitted} {TRIM_MARKER} ...]\n{tail_part}"

    async def apply(self, context: ContextState) -> bool:
        messages = context.messages
        tool_names: dict[str, str] = {}
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            for block in msg.get("content") or ():
                if isinstance(block, dict) and "toolUse" in block:
                    tu = block["toolUse"]
                    if isinstance(tu, dict) and "toolUseId" in tu and "name" in tu:
                        tool_names[tu["toolUseId"]] = tu["name"]

        positions: list[tuple[int, int]] = []
        for msg_idx, msg in enumerate(messages):
            if not isinstance(msg, dict):
                continue
            for block_idx, block in enumerate(msg.get("content") or ()):
                if not isinstance(block, dict) or "toolResult" not in block:
                    continue
                tr = block["toolResult"]
                if not isinstance(tr, dict) or tr.get("status") == "error":
                    continue
                if tool_names.get(tr.get("toolUseId", ""), "") in self.exempt_tools:
                    continue
                positions.append((msg_idx, block_idx))

        older = positions[:-self.preserve_recent] if self.preserve_recent > 0 else positions
        eligible: list[tuple[int, int]] = []
        for msg_idx, block_idx in older:
            tr = messages[msg_idx]["content"][block_idx]["toolResult"]
            if any(
                isinstance(c, dict) and isinstance(c.get("text"), str) and self._qualifies(c["text"])
                for c in tr.get("content") or ()
            ):
                eligible.append((msg_idx, block_idx))

        if not eligible or len(eligible) < self.batch_size:
            return False

        for msg_idx, block_idx in eligible:
            block = messages[msg_idx]["content"][block_idx]
            tr = block["toolResult"]
            new_content = [
                {**c, "text": self._preview(c["text"])}
                if isinstance(c, dict) and isinstance(c.get("text"), str) and self._qualifies(c["text"])
                else c
                for c in tr.get("content") or ()
            ]
            messages[msg_idx]["content"][block_idx] = {**block, "toolResult": {**tr, "content": new_content}}
        return True


def build_context_kwargs(ctx: dict[str, Any]) -> dict[str, Any]:
    """Agent kwargs for context management: BatchTrimStrategy + Offload safety nets, else sliding window."""
    try:
        from strands.experimental.context_manager import ContextManager, Offload

        strategies: list[Any] = []
        trim = ctx.get("trim_old_results")
        exempt_tools = (
            list(trim.get("exempt_tools", ["fetch_url", "web_search"]))
            if isinstance(trim, dict)
            else ["fetch_url", "web_search"]
        )
        if trim:
            strategies.append(
                BatchTrimStrategy(
                    preserve_recent=int(trim.get("preserve_recent", 12)),
                    batch_size=int(trim.get("batch_size", 8)),
                    threshold_tokens=int(trim.get("threshold_tokens", 400)),
                    preview_tokens=int(trim.get("preview_tokens", 150)),
                    exempt_tools=frozenset(exempt_tools),
                )
            )
        target = [f"!{t}" for t in exempt_tools] or "tool_results"
        strategies += [
            Offload.truncate(target).when(threshold=int(ctx.get("offload_threshold_tokens", 6000))),
            Offload.summarize("*").when(
                utilization=float(ctx.get("summarize_utilization", 0.8)),
                preserve_recent=int(ctx.get("preserve_recent", 4)),
            ),
        ]
        return {"context_manager": ContextManager(strategies=strategies)}
    except ImportError:  # pragma: no cover - older strands
        from strands.agent.conversation_manager import SlidingWindowConversationManager

        return {"conversation_manager": SlidingWindowConversationManager()}
