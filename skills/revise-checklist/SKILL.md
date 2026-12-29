---
slug: revise-checklist
description: Revise fix-ordering, edit-early pacing, scope boundaries, and run_checks verification rules.
agents:
  - builder
  - bug-fixer
phases:
  - revise
---

# Revise checklist playbook

## 1. Start from `## What to fix`
- `## What to fix` at the top of the task message lists each failing agent check from the previous factory review, the verdict reason, and each failing CI check.
- Treat the previous factory review, PR `checks`, review threads, and diff below it as supporting detail.
- Treat the planned files in `plan comment` as your scope boundary — do not add unrelated files or new scope.

## 2. Edit early (avoid token exhaustion)
- Aim to make your first `edit_file` call within your first 6 tool calls.
- The PR diff already shows the changed files, so do not re-read whole files; use `search_files` with a narrow pattern or a targeted `read_file` line range only for what a specific edit needs.
- Every turn resends all prior conversation context, so excessive reading burns the token budget. An `[edit_guard]` line in a tool result means you have read enough — stop reading and edit now.

## 3. Fix ordering and partial revise
1. Fix failing CI checks first (typecheck, lint, or test failures), commit, then address the remaining items in `## What to fix` order.
2. Fix failures at their root cause; never delete, skip, or weaken tests, and never loosen types or lint rules to silence an error.
3. If `## What to fix` asks for more work than this run can finish (such as missing files or an unbuilt feature), land the CI fix and what fits safely inside scope, and list what remains in `notes` and `body`. A partial revise that turns CI green is better than a run that edits nothing.

## 4. Verify and commit
1. Run `run_checks` (the only way to run the full test suite, lint, or typecheck) until green or until a `[latency_guard]` / `[budget_guard]` message tells you to wrap up.
2. Retry at most 3 times on the same failure; if it still fails, stop and set `checks_passed: false` with the failure summary in `notes`.
3. Commit with `git_commit` (one commit, or a few logical commits): imperative subject under 72 chars ending with `(#N)`, short body explaining why, and the `Co-Authored-By` trailer from `.agents/conventions.md`.
4. Ensure `run_checks` passed after your final `edit_file` before setting `checks_passed: true`.
