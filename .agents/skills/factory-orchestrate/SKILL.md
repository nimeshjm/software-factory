---
name: factory-orchestrate
description: Run a change to the software factory end to end from a Neon, Carbon, or Argon main session — orient in HANDOFF.md and CONTRACTS.md, run read-only research via research subagents on Hydrogen (flash) or pro for deep architecture, update CONTRACTS.md first, dispatch parallel scoped factory-implementer subagents on Hydrogen (flash) with pro escalation for complex work, run independent fresh-context diff review via factory-reviewer, verify git diff and run full verification, and update HANDOFF.md. Use for planned work or any change spanning multiple areas of the repo.
---

# Orchestrating factory work

The main Antigravity session orchestrates and owns the decisions; subagents do the legwork.

| Role | Who | Does |
|---|---|---|
| Orchestrate | main session (**Neon** / **Carbon** / **Argon**) | scope, `CONTRACTS.md`, work packages, `git diff` review, full verification, `HANDOFF.md` update |
| Research | `invoke_subagent` (`TypeName: "research"`, `Model: "flash"` **Hydrogen**; `Model: "pro"` / `"inherit"` **Neon** / **Carbon** / **Argon** for deep architectural questions) | read-only questions about this repo, the target, external APIs, and limits, using [references/factory-researcher.md](./references/factory-researcher.md) |
| Implement | `factory-implementer` (`define_subagent`, `invoke_subagent` with `Model: "flash"` **Hydrogen**; escalate to `Model: "pro"` **Argon** / **Carbon** / **Neon** only for complex reasoning) | one scoped work package each, with tests and area checks, using [references/factory-implementer.md](./references/factory-implementer.md) |
| Review | `factory-reviewer` (`define_subagent` with `EnableWriteTools: false`, fresh-context `invoke_subagent` with `Model: "pro"` / `"inherit"` **Neon** / **Carbon** / **Argon**; `Model: "flash"` **Hydrogen** for trivial diffs) | independent 3rd-amigo diff review against `CONTRACTS.md`, invariants, tests, edge cases, and WCAG/security, using [references/factory-reviewer.md](./references/factory-reviewer.md) |

## 1. Orient

Read `HANDOFF.md`, then `CONTRACTS.md` `## Index` and open only the sections the change touches. If the work is a plan in `HANDOFF.md`, start from it rather than redesigning.

## 2. Research (only what is still unknown)

Spawn read-only research subagents via `invoke_subagent` with `TypeName: "research"` and `Model: "flash"` (**Hydrogen**) for standard read-only lookups, in parallel when independent; use `Model: "pro"` or `"inherit"` (**Neon** / **Carbon** / **Argon**) for deep architectural questions. Pass the role instructions from [references/factory-researcher.md](./references/factory-researcher.md), give each subagent a narrow question, and state what is already known. Skip research when the answer is a lookup you can do directly in a couple of tool calls.

## 3. Contract first

Write the `CONTRACTS.md` changes yourself before any implementation: new fields, files, labels, endpoints, profile sections. The four areas (harness, prompts, scripts and workflows, control plane) are built against it in parallel and only agree because of it.

## 4. Work packages

Split the change into packages with disjoint file sets, usually one per area. Define the implementer role once with `define_subagent`:
- `Name: "factory-implementer"`
- `EnableWriteTools: true`
- system prompt from [references/factory-implementer.md](./references/factory-implementer.md)

Invoke each package via `invoke_subagent` with `TypeName: "factory-implementer"` and `Model: "flash"` (**Hydrogen**) for scoped packages; escalate to `Model: "pro"` (**Argon** / **Carbon** / **Neon**) only when a package requires complex reasoning. Brief each subagent with:
- the goal and the `CONTRACTS.md` sections it implements;
- the exact files it owns, and that it must not touch others;
- the acceptance checks (named tests, commands);
- what is already decided, so it does not redesign.

Run independent packages in parallel; run dependent ones in order. Use `Workspace: "share"` only when parallel packages must touch the same file.

## 5. Review and verify

Before running final verification and handing off, run an independent 3rd-amigo review in a fresh context. Define the reviewer role once with `define_subagent`:
- `Name: "factory-reviewer"`
- `EnableWriteTools: false`
- system prompt from [references/factory-reviewer.md](./references/factory-reviewer.md)

Invoke a fresh-context `factory-reviewer` via `invoke_subagent` (`TypeName: "factory-reviewer"`, default `Model: "pro"` or `"inherit"` **Neon** / **Carbon** / **Argon**; `Model: "flash"` **Hydrogen** for trivial diffs), passing:
- the current `git diff` and any untracked file paths/contents;
- the relevant `CONTRACTS.md` sections and work-package acceptance checks.

Route any blocking findings or follow-up fixes back to the owning `factory-implementer` via `send_message` using its `conversationId` (preserving its context) rather than spawning a fresh implementer. If `factory-reviewer` returned `request_changes`, invoke a new fresh-context `factory-reviewer` pass on the updated diff after fixes until it returns `approve`.

Read each diff yourself (`git diff`); do not trust a subagent report alone. Then run the full verification suite in the main session:

```sh
uv run pytest -q
# or, when running offline/sandboxed:
.venv/bin/pytest -q

cd control-plane && npm test && npx tsc --noEmit && XDG_CONFIG_HOME=/tmp npx wrangler deploy --dry-run
actionlint && shellcheck -x scripts/*.sh && scripts/check-config-sync.sh
```

## 6. Hand off

Update `HANDOFF.md`: state of the work, verification table, anything left for the owner. Commit and push only when the owner asks.

Owner-only actions, never delegated and never run without the owner asking: `gh workflow run` (including `dry_run=true` graduations), `wrangler deploy`, `gh secret set`, GitHub App permission changes, merging target PRs, anything that reads `.env` values.
