---
slug: issue-splitting
description: Size limits, split-depth cap, {child:K} dependencies, and child-issue template when splitting work.
agents:
  - triage
  - builder
  - bug-fixer
phases:
  - triage
  - plan
---

# Issue splitting playbook

Every non-spike backlog item and implementation plan MUST fit `size:S`: at most `limits.max_plan_files` files (default 3, counting all paths including tests, docs, and deletions) and under ~100 changed lines (excluding deleted files and lockfiles from lines), delivered as one vertical slice (code + test + doc for one behaviour).

## Split-depth cap (`MAX_SPLIT_DEPTH = 3`)
Before splitting, inspect the parent issue body for `<!-- factory:split-depth N -->`:
- If `<!-- factory:split-depth 3 -->` (or higher) is already present, do **not** split further:
  - **Triage:** add `needs-human`, remove `status:backlog`, `status:plan-review`, and `plan:approved`, and explain in `comment` that manual breakdown is required.
  - **Plan (`builder` / `bug-fixer`):** set `needs_human: true`, `files: []`, `steps: []`, `split_issues: []`, and explain in `risk_notes` why manual breakdown is required.

## Child issue structure (2 to 10 `size:S` children)
Order children with prerequisites first. Each child must be a single `size:S` vertical slice with:
- **`title`**: imperative, under 80 chars.
- **`labels`**: include `size:S`, type (`feature`/`enhancement`/`chore`/`bug`/`performance`), `priority:*`, and `risk:*` (and `status:backlog` in triage `new_issues`). Never label a child `size:M` or `size:L`.
- **`body`**:
  - **Context**: one concise paragraph explaining the slice.
  - **Acceptance criteria**: crisp, checkable checklist verifiable by a test or command.
  - **Out of scope**: what belongs to sibling slices or later work.
  - **Depends on**: `Depends on {child:K}` (1-based index into your child list for sibling prerequisites), `Depends on #N` for an existing issue, or `Depends on: none`.

## Triage rules (`TriageProposal`)
Returning `size:M` or `size:L` with `new_issues: []` (or `status:backlog` without `size:S`) for a trusted non-spike issue below split depth 3 is **forbidden** and rejected by the pipeline. Choose one of:
1. **Split**: on the parent issue, add `epic` and remove `status:backlog`, `status:plan-review`, and `plan:approved` (never set `status:backlog` on the parent). Propose 2 to 10 `size:S` children in `new_issues` with `parent` set to the parent issue number (never add `epic` without 2+ new children in `new_issues`, even when citing existing issues in `comment`).
2. **Downsize**: only if code inspection proves the issue genuinely fits `size:S` (at most `limits.max_plan_files` files and ~100 lines, single vertical slice) — set `size:S` and `status:backlog`, and explain why in `comment`.
3. **Needs human**: only if intent is genuinely ambiguous — add `needs-human`, remove `status:backlog`, and state in one sentence what a human must decide.

## Plan rules (`PlanArtifact`)
When research shows a non-spike item exceeds `size:S` (even if labeled `size:S`), split via `split_issues` instead of planning an oversized change (plans exceeding `limits.max_plan_files` without `split_issues` are rejected with `oversize_plan`):
- Propose 2 to 10 `size:S` child issues in `split_issues` using the child structure above.
- Set `files: []`, `steps: []`, and `needs_human: false` (unless a `needs_human` condition applies).
- Summarize the split and child ordering in `plan_md`. The pipeline converts the parent into an `epic` and creates the children; any child that still exceeds `size:S` when planned splits further up to depth 3.
