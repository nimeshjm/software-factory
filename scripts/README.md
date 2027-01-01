# scripts/

Shared shell glue (`set -euo pipefail`, `jq` for JSON, no secrets echoed, `shellcheck -x` clean). Run from the repo root. Directories: `inputs/`, `out/`, `work/` (override with `INPUTS_DIR`, `OUT_DIR`, `WORK_DIR`). Contract details live in [`../CONTRACTS.md`](../CONTRACTS.md).

| Script | Purpose | Token |
|---|---|---|
| `lib.sh` | Shared helpers sourced by all scripts: logging, `die` (writes first message to `out/step-error.txt`), `gh_retry`, `transient_gh_error`, `create_pr`, `fetch_pr_json`, `upsert_comment`, `edit_labels`, `sanitize` | none |
| `gather-inputs.sh json\|phases\|context\|verify\|security\|pr` | Writes `inputs/*.json` per `CONTRACTS.md`. `json` fetches `factory.yml` from the default branch and runs `validate-profile --write`; `context` copies `profile.context_files`; `security` records non-200 feeds as `available:false` and skips tracked issues whose feed is unavailable | App token (`GH_TOKEN`) |
| `run-phases.sh` | Loops the harness over `$PHASES`, copies each phase to `out/phases/<phase>/`, writes `out/phases_ok.txt`; stops after `plan` when `plan-gate` holds | none (minimal env) |
| `apply-proposal.sh <agent> [--auto\|phase]` | Validates proposal, runs `output_guard`, and performs the only GitHub mutations in the factory | fresh App token |
| `salvage-run.sh` | Post-step for failed `builder`/`bug-fixer` runs (never fails the job). Failed `implement` pushes `work/` to `backup/<N>-attempt<k>-<stop_reason>`; failed `revise` (with `PR` set) pushes `work/` to `backup/<N>-revise-attempt<k>-<stop_reason>`; failed `revise` apply with `out/revise-guard-ok` pushes committed-only work to `backup/<N>-revise-attempt<k>-apply_failed` (never pushes to the PR head branch). On non-`revise` issue runs, resets `status:in-progress` → `status:backlog` and posts `<!-- factory:failure -->` | apply token (`GH_TOKEN`) |
| `ledger-post.sh started\|finished` | Posts run lifecycle and aggregated `out/phases/*/result.json` metrics to the control plane; never fails the job | `FACTORY_TOKEN` |
| `wait-for-deploy.sh` | Polls `${TARGET_BASE_URL}${smoke.version.path}` until `sha_field == EXPECTED_SHA` or 10 min; writes `inputs/deploy.json` (`{"skipped": true}` if unconfigured); always exit 0 | `SMOKE_AUTH_TOKEN` (optional) |
| `canary-rollout.sh [--dry-run]` | Progressive Cloudflare Worker rollout (`10% → 50% → 100%`) gated by `smoke/http.spec.ts` and `honeycomb-query.sh` SLO error budget, with automatic rollback to the previous version (`CONTRACTS.md` `## Deploy & verify`) | `CLOUDFLARE_API_TOKEN`, `HONEYCOMB_QUERY_KEY` |
| `honeycomb-query.sh` | Runs `python -m factory.tools.honeycomb` against `factory.config.json#honeycomb.mcp_url` and writes `inputs/honeycomb.json` | `HONEYCOMB_QUERY_KEY` |
| `honeycomb-board.sh [--dry-run] [--triggers]` | Validates and applies `docs/honeycomb/` (derived columns, queries, annotations, `factory` + `factory-prompts` boards, optional triggers) via Honeycomb API; skips items missing columns with a warning; `--dry-run` needs no key | `HONEYCOMB_CONFIG_KEY` |
| `check-config-sync.sh` | CI check keeping `control-plane/wrangler.jsonc`, `control-plane/src/config.ts`, and `agent-run.yml` timeout map synced with `factory.config.json` | none |
| `preflight-labels.sh` | Idempotent `gh label create --force` for every label in `factory.config.json` | App token or PAT |

Repository variables (non-secret): `FACTORY_URL`, `TARGET_BASE_URL`.

## Harness CLIs this code relies on

- `uv run python -m factory.run --agent A --phase P --inputs inputs/ --out out/` (exit `0` only on success; phases share `out/` so prior `research.md`/`plan.md` persist).
- `uv run python -m factory.schemas validate --agent A --phase P --file F` (exit `1` on invalid schema).
- `uv run python -m factory.schemas validate-profile --file inputs/factory.json --write` (validates and fills defaults).
- `uv run python -m factory.schemas check-context --profile P --root DIR` (fails when context files exceed `limits.max_context_chars`).
- `uv run python -m factory.guards.output_guard --file F [--file G] --profile inputs/factory.json` (stdout JSON `{blocked, findings}`, exit `2` when blocked).
- `uv run python -m factory.policy classify-autonomy --pr pr.json --factory factory.json` (`dark` or `lit`).
- `uv run python -m factory.policy plan-gate --issue inputs/issue.json --factory inputs/factory.json --plan out/proposal.json` (`{hold, reasons}`).
- `uv run python -m factory.policy triage-normalize --issue inputs/issue.json --factory inputs/factory.json --proposal out/proposal.json` (enforces `size:S` splits, label inheritance, `{child:K}` rules).
- `uv run python -m factory.policy amigos --factory inputs/factory.json` (prints named amigos per role, `two_hats`, `any`).
- `uv run python -m factory.policy merge-policy --pr pr.json --factory factory.json [--plan-files plan_files.json] --trigger cron|webhook` (`{merge, reasons}`).
- `uv run python -m factory.tools.honeycomb --profile inputs/factory.json --agent <agent> --out inputs/honeycomb.json [--deploy inputs/deploy.json]`.
- `uv run python -m factory.scorers validate|run` (validates `scorers/*/scorer.md` rubrics; grades completed runs).
- `uv run python -m factory.benchmarks validate|run` (validates suites and replays SHA-pinned tasks).

## Script-specific gotchas

- **Mention sanitisation:** `sanitize` neutralises `@mentions` (zero-width space after `@`) on model-generated text only; pipeline-rendered tables and footers (such as `Plan at a glance` `Amigos` rows and `amigos_footer`) keep real `@login` mentions.
- **`plan-files` marker:** `apply_plan` embeds `<!-- factory:plan-files {"files":[...]} -->` in the plan comment; `gather-inputs.sh` and `merge-policy` read it back as `plan_files.json`.
- **Trigger & PR checkout trust:** `--trigger` is inferred as `cron` when `pr.json.author == "app/dependabot"`, else `webhook`. Workflows check out a PR head only for `reviewer` when the author is `app/<app_slug>` or `app/dependabot` and the head is not a fork; all other runs check out the target default branch.
- **Error propagation:** `lib.sh`'s `die` writes the first failure message into `out/step-error.txt`, which `salvage-run.sh` and `ledger-post.sh finished` attach (clipped to 300 chars, plus up to two `; blocked:` `tool_guard` details).
- **Created PR handoff:** `apply_implement` writes the new PR number to `out/created-pr.txt` for `ledger-post.sh finished` (spike runs write no PR and leave it absent).
- **Policy contracts:** label allowlists/filtering, `new_issues` `{child:K}` and `parent` rules, plan holds, spike verification (`check-findings` + `evidence-table`), `post_review` event mapping, `revise` label swaps, `ci_fix`, and `security-triage` caps/auto-resolution are specified in `CONTRACTS.md` (`## Labels`, `## Post-step rules the scripts must honour`, `## Web research (web_search, fetch_url) and spikes`, `## Security triage`).
