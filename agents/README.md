# Agent prompts

System prompts for the factory's Strands agents, loaded by `factory/prompts.py` (called from `factory/run.py`). Prompts define role, rules, and output expectations; tools, limits, and guardrails live in code.

## Layout and loading

| Agent | Prompt file(s) | Phases |
|---|---|---|
| triage | `triage/PROMPT.md` | `triage` |
| builder | `builder/research.md`, `plan.md`, `implement.md`, `revise.md` | `research`, `plan`, `implement`, `revise` |
| bug-fixer | `bug-fixer/research.md`, `plan.md`, `implement.md`, `revise.md` | `research`, `plan`, `implement`, `revise` |
| reviewer | `reviewer/PROMPT.md` (+ `_shared/review-template.md`) | `review` |
| verifier | `verifier/PROMPT.md` | `verify` |
| incident-responder | `incident-responder/PROMPT.md` | `respond` |
| security-triage | `security-triage/PROMPT.md` | `triage` |

- Single-phase agents load `agents/<name>/PROMPT.md`; multi-phase agents load `agents/<name>/<phase>.md`, handing off via `out/research.md` and `out/plan.md`.
- Prompts load strictly from the factory checkout, never from the target workspace.
- Tools, limits, `max_model_calls`, and timeouts come from `factory.config.json`. Keep each prompt's named tools synced with config.
- Every run emits structured output validated against `factory/schemas/`. Change `CONTRACTS.md` first, then schemas, then prompts.
- Each phase prompt contains literal `{{target_profile}}` **exactly once**, replaced at runtime with `## Target profile` rendered from `inputs/factory.json`. Target domain knowledge lives in the target's `.agents/*.md` and `docs/product-spec.md`, never under `agents/` (enforced by `tests/test_no_target_leaks.py`).
- Shared rules (read order, `<untrusted>` handling, hard rules, size limits) are intentionally repeated so each prompt stands alone. CI prompt lint (`.github/workflows/ci.yml`) checks that every `agents/**/*.md` is non-empty, mentions `proposal`, and that each phase prompt contains `{{target_profile}}` exactly once; `tests/test_prompts_revise.py` also guards against the retired read-order line.

## Propose / act split

Agents propose; pipelines act. The agent process receives only `GEMINI_API_KEY`, optional `GEMINI_FREE_API_KEY`, `HONEYCOMB_QUERY_KEY` (`incident-responder` only), and `TAVILY_API_KEY` (`builder`/`bug-fixer`, read inside web tools and never exported to shell) — no GitHub, Cloudflare, or smoke tokens. `scripts/apply-proposal.sh` re-validates `proposal.json`, runs the secret scan, and performs every GitHub mutation.

For prompt authors:
- Never instruct an agent to push, open PRs, comment, or label — describe proposal fields instead.
- Never include secrets, tokens, or credentials.
- Enforce safety invariants in code (tool guard, policy), not prose alone.
- Keep prompts clear on: never deploy, never run forbidden profile commands, never ask questions, emit the proposal, and wrap up when a guard fires.

## Three amigos mapping

- **Product (intent):** triage, `research.md`, `plan.md` (humans own issues, `docs/product-spec.md`, `plan:approved` on `plan_review.hold_on` labels).
- **Development (direction):** `implement.md` (humans own `.agents/*`, `factory.yml`, `autonomy:lit` PR approvals).
- **Testing (coherence):** reviewer, verifier, incident-responder, security-triage (humans own "questions for the human" review items).

Full boundary: [`../docs/three-amigos.md`](../docs/three-amigos.md). Keep `amigos` out of prompts (pipeline renders them), tag human review questions `(product)`/`(development)`/`(testing)`, and keep plan `steps`, `files`, and `risk_notes` exact for the `Plan at a glance` table.
