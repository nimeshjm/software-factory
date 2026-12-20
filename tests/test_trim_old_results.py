"""Prefix-cache-friendly BatchTrimStrategy and safety-net Offload.truncate behaviour."""

from __future__ import annotations

import asyncio
import copy
from typing import Any

from strands import Agent, tool
from strands.experimental.context_manager import ContextState, ContextStrategy

from factory.fake_model import FakeModel
from factory.guards.context_guard import TRIM_MARKER, BatchTrimStrategy, build_context_kwargs
from factory.tools.files import read_file


class _RecordingModel(FakeModel):
    def __init__(self, script: list[dict[str, Any]] | None = None) -> None:
        super().__init__(script=script)
        self.snapshots: list[list[Any]] = []

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):  # type: ignore[override]
        self.snapshots.append(copy.deepcopy(list(messages)))
        async for ev in super().stream(messages, tool_specs=tool_specs, system_prompt=system_prompt, **kwargs):
            yield ev


def _tool_result_texts(messages: list[dict[str, Any]], tool_name: str | None = None) -> list[str]:
    names: dict[str, str] = {}
    for m in messages:
        for b in m["content"]:
            if "toolUse" in b:
                names[b["toolUse"]["toolUseId"]] = b["toolUse"]["name"]
    out: list[str] = []
    for m in messages:
        for b in m["content"]:
            if "toolResult" in b and (tool_name is None or names.get(b["toolResult"]["toolUseId"]) == tool_name):
                out.append("".join(c.get("text", "") for c in b["toolResult"]["content"]))
    return out


def test_batch_trim_conforms_to_context_strategy_protocol():
    strat = BatchTrimStrategy()
    assert isinstance(strat, ContextStrategy)
    assert strat.name == "factory:batch-trim"


def test_batch_trim_hysteresis_preserves_prefix_between_waves(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSPACE", str(tmp_path))
    (tmp_path / "big.txt").write_text("\n".join(f"line {i} " + "x" * 60 for i in range(100)))
    ctx = {
        "offload_threshold_tokens": 6000,
        "trim_old_results": {
            "preserve_recent": 3,
            "batch_size": 4,
            "threshold_tokens": 400,
            "preview_tokens": 150,
            "exempt_tools": ["fetch_url", "web_search"],
        },
    }
    script = [{"tool": "read_file", "input": {"path": "big.txt"}}] * 12 + [{"text": "done"}]
    model = _RecordingModel(script=script)
    agent = Agent(model=model, tools=[read_file], callback_handler=None, **build_context_kwargs(ctx))
    agent("go")

    # 13 model calls total: call idx k has k toolResults before it (k = 0..12).
    assert len(model.snapshots) == 13

    # (a) Turns 0..6 (< preserve_recent + batch_size = 7 results): aged-out results < batch_size -> no mutation;
    # every prior message stays byte-identical across turns.
    for k in range(1, 7):
        prev = model.snapshots[k - 1]
        assert model.snapshots[k][: len(prev)] == prev
        assert not any(TRIM_MARKER in t for t in _tool_result_texts(model.snapshots[k]))

    # (b) Turn 7 (7 toolResults: 4 older == batch_size=4) triggers wave 1: 0..3 compacted, recent 4..6 whole.
    wave1 = _tool_result_texts(model.snapshots[7])
    assert len(wave1) == 7
    assert [TRIM_MARKER in t for t in wave1] == [True] * 4 + [False] * 3
    # Verify 60% head / 40% tail of 150 * 4 = 600 chars (360 / 240).
    first_line_head = wave1[0].split(f"\n[... ")[0]
    first_line_tail = wave1[0].split("...]\n", 1)[1]
    assert len(first_line_head) == 360 and len(first_line_tail) == 240

    # (c) Subsequent turns 8..10 (8..10 results: 1..3 newly aged-out < batch_size=4) stay byte-identical.
    for k in range(8, 11):
        prev = model.snapshots[k - 1]
        assert model.snapshots[k][: len(prev)] == prev

    # Wave 2 at snapshot[11] (11 results: 0..3 already trimmed, 4..7 trimmed now, 8..10 whole).
    wave2 = _tool_result_texts(model.snapshots[11])
    assert len(wave2) == 11
    assert [TRIM_MARKER in t for t in wave2] == [True] * 8 + [False] * 3

    # Final snapshot[12] (12 results: 1 newly aged-out < batch_size=4) keeps prefix byte-identical to snapshot[11].
    assert model.snapshots[12][: len(model.snapshots[11])] == model.snapshots[11]
    final_texts = _tool_result_texts(agent.messages, "read_file")
    assert [TRIM_MARKER in t for t in final_texts] == [True] * 8 + [False] * 4


def test_batch_trim_exempts_tools_errors_and_preserves_tool_use():
    big_text = "A" * 1200 + "B" * 1200
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": [{"text": "go"}]},
        {
            "role": "assistant",
            "content": [
                {"toolUse": {"toolUseId": "t1", "name": "fetch_url", "input": {"url": "https://x"}}},
                {"toolUse": {"toolUseId": "t2", "name": "web_search", "input": {"query": "q"}}},
                {
                    "toolUse": {
                        "toolUseId": "t3",
                        "name": "edit_file",
                        "input": {"path": "a.py", "new_str": "Z" * 3000},
                    },
                    "reasoningSignature": "sig-abc",
                },
                {"toolUse": {"toolUseId": "t4", "name": "read_file", "input": {"path": "1.py"}}},
                {"toolUse": {"toolUseId": "t5", "name": "read_file", "input": {"path": "2.py"}}},
                {"toolUse": {"toolUseId": "t6", "name": "read_file", "input": {"path": "3.py"}}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"toolResult": {"toolUseId": "t1", "status": "success", "content": [{"text": big_text}]}},
                {"toolResult": {"toolUseId": "t2", "status": "success", "content": [{"text": big_text}]}},
                {"toolResult": {"toolUseId": "t3", "status": "error", "content": [{"text": big_text}]}},
                {
                    "toolResult": {
                        "toolUseId": "t4",
                        "status": "success",
                        "content": [{"text": big_text}, {"json": {"keep": True}}],
                    }
                },
                {"toolResult": {"toolUseId": "t5", "status": "success", "content": [{"text": big_text}]}},
                {"toolResult": {"toolUseId": "t6", "status": "success", "content": [{"text": big_text}]}},
            ],
        },
    ]
    strat = BatchTrimStrategy(
        preserve_recent=1,
        batch_size=2,
        threshold_tokens=400,
        preview_tokens=150,
        exempt_tools=frozenset({"fetch_url", "web_search"}),
    )
    ctx = ContextState(messages=messages, agent=None, utilization=0.1)  # type: ignore[arg-type]
    acted = asyncio.run(strat.apply(ctx))
    assert acted is True

    results = messages[2]["content"]
    # fetch_url, web_search, and error result are never trimmed
    assert results[0]["toolResult"]["content"][0]["text"] == big_text
    assert results[1]["toolResult"]["content"][0]["text"] == big_text
    assert results[2]["toolResult"]["content"][0]["text"] == big_text
    # t4 and t5 were compacted; non-text block and metadata preserved; t6 (preserve_recent=1) stayed whole
    assert TRIM_MARKER in results[3]["toolResult"]["content"][0]["text"]
    assert results[3]["toolResult"]["content"][1] == {"json": {"keep": True}}
    assert results[3]["toolResult"]["toolUseId"] == "t4" and results[3]["toolResult"]["status"] == "success"
    assert TRIM_MARKER in results[4]["toolResult"]["content"][0]["text"]
    assert results[5]["toolResult"]["content"][0]["text"] == big_text
    # toolUse input and reasoningSignature never mutated
    edit_use = messages[1]["content"][2]
    assert edit_use["toolUse"]["input"]["new_str"] == "Z" * 3000
    assert edit_use["reasoningSignature"] == "sig-abc"


def test_eager_offload_safety_net_respects_exempt_tools_and_6000_threshold():
    @tool
    def fetch_url(url: str) -> str:
        return "F" * 28_000

    @tool
    def web_search(query: str) -> str:
        return "W" * 28_000

    @tool
    def read_file(path: str) -> str:
        return "R" * 20_000

    @tool
    def shell_in_workspace(cmd: str) -> str:
        return "S" * 28_000

    ctx = {
        "offload_threshold_tokens": 6000,
        "trim_old_results": {
            "preserve_recent": 12,
            "batch_size": 8,
            "threshold_tokens": 400,
            "preview_tokens": 150,
            "exempt_tools": ["fetch_url", "web_search"],
        },
    }
    script = [
        {"tool": "fetch_url", "input": {"url": "https://example.com"}},
        {"tool": "web_search", "input": {"query": "strands"}},
        {"tool": "read_file", "input": {"path": "a.py"}},
        {"tool": "shell_in_workspace", "input": {"cmd": "cat big"}},
        {"text": "done"},
    ]
    agent = Agent(
        model=FakeModel(script=script),
        tools=[fetch_url, web_search, read_file, shell_in_workspace],
        callback_handler=None,
        **build_context_kwargs(ctx),
    )
    agent("go")

    assert _tool_result_texts(agent.messages, "fetch_url") == ["F" * 28_000]
    assert _tool_result_texts(agent.messages, "web_search") == ["W" * 28_000]
    assert _tool_result_texts(agent.messages, "read_file") == ["R" * 20_000]
    shell_texts = _tool_result_texts(agent.messages, "shell_in_workspace")
    assert len(shell_texts) == 1 and shell_texts[0].startswith("[Truncated")


def test_without_trim_setting_omits_batch_trim_and_preserves_default_exempt_tools():
    @tool
    def fetch_url(url: str) -> str:
        return "F" * 28_000

    @tool
    def web_search(query: str) -> str:
        return "W" * 28_000

    kw = build_context_kwargs({})
    strats = kw["context_manager"]._strategies
    assert not any(isinstance(s, BatchTrimStrategy) for s in strats)

    script = [
        {"tool": "fetch_url", "input": {"url": "https://example.com"}},
        {"tool": "web_search", "input": {"query": "strands"}},
        {"text": "done"},
    ]
    agent = Agent(model=FakeModel(script=script), tools=[fetch_url, web_search], callback_handler=None, **kw)
    agent("go")
    assert _tool_result_texts(agent.messages, "fetch_url") == ["F" * 28_000]
    assert _tool_result_texts(agent.messages, "web_search") == ["W" * 28_000]
