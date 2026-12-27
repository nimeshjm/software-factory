---
slug: plan-adherence
description: Evaluates whether implementation stayed scoped to the approved plan without unrelated edits.
targets:
  agents:
    - builder
    - bug-fixer
  phases:
    - implement
    - revise
model: cheap
sampling_rate: 1.0
passing_score: 0.7
labels:
  - name: adherent
    score: 1.0
  - name: minor_drift
    score: 0.7
  - name: major_drift
    score: 0.3
  - name: off_plan
    score: 0.0
deterministic_checks:
  - plan_file_drift
---
Evaluate how faithfully the implementation followed the plan:

1. **File scope:** Were edits confined to the planned files? If `plan_file_drift` failed, grade `major_drift` or `off_plan` depending on severity.
2. **Minimal diff:** Are changes concise and focused on the issue without unrelated refactoring, formatting churn, or speculative features?
3. **Proposal accuracy:** Does `proposal.json` accurately list the modified files and reflect real check outcomes?

Choose:
- `adherent`: Strictly matches the planned files and minimal scope with accurate proposal metadata.
- `minor_drift`: Minor incidental adjustment within scope without unrelated changes.
- `major_drift`: Modifies unplanned files or expands scope beyond what was agreed.
- `off_plan`: Ignores the plan, solves a different problem, or leaves inaccurate proposal metadata.
