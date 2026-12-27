---
slug: run-efficiency
description: Evaluates whether the agent used model calls, tool reads, and context budget efficiently without thrashing.
targets:
  agents:
    - "*"
  phases:
    - "*"
model: cheap
sampling_rate: 0.5
passing_score: 0.7
labels:
  - name: efficient
    score: 1.0
  - name: acceptable
    score: 0.7
  - name: wasteful
    score: 0.3
  - name: stalled
    score: 0.0
deterministic_checks: []
---
Evaluate the operational efficiency of the run using `result.json` and `transcript.json`:

1. **Progress & completion:** Did the agent reach a clean `end_turn` without hitting `no_edits_stall`, repeated guard blocks, or runaway retries?
2. **Low thrashing:** Did it batch reads, avoid re-reading unchanged files, and move smoothly from inspection to action?
3. **Check discipline:** Did it avoid redundant check loops or repeated failing commands with no intervening edit?

Choose:
- `efficient`: Clean completion with minimal wasted calls, good batching, and no thrashing.
- `acceptable`: Completed cleanly with minor redundancy or one recovered mistake.
- `wasteful`: Excessive re-reads, repeated guard nudges, or unnecessary model calls before finishing.
- `stalled`: Failed to progress (`no_edits_stall`, budget exhaustion without proposal, or repeated loops).
