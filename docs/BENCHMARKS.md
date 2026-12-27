# Benchmarks

`factory.benchmarks` is a standalone, SHA-pinned task replay harness for regression-testing model swaps, prompt trims, `BatchTrimStrategy` compaction changes, and guard updates before merging to `main`.

Benchmarks are **never** registered in `factory.config.json#agents` and hold zero GitHub, Cloudflare, Honeycomb, or smoke tokens.

## Suite Layout

```text
<suite-dir>/
├── suite.yaml
├── repo.bundle                  # optional self-contained git bundle (or pass --repo <path>)
├── tasks/
│   └── <slug>.yaml              # strict 40-char lowercase hex starting_ref
├── inputs/
│   └── <slug>/
│       ├── issue.json
│       ├── factory.json
│       ├── plan.md              # optional
│       ├── plan_files.json      # optional
│       └── context/
└── scripts/                     # optional FakeModel scripts for offline CI replay
```

- `suite.yaml` (`BenchmarkSuite`, `extra="forbid"`): `schema_version: 1`, `name`, `target_repo`, `repo_path` (optional), `budget_cap_usd` (default `0.0` = free-tier-only), `configurations` (named overrides for `models`, `context`, `prompts_root`, `fake_model`, `fake_script`), and `scorers` (optional list of scorer slugs from `scorers/`).
- `tasks/<slug>.yaml` (`BenchmarkTask`, `extra="forbid"`): `slug` (matches filename), `description`, `agent`, `phases`, strict 40-char lowercase hex `starting_ref`, `inputs_dir`, and `expected` deterministic assertions (`stop_reason_in`, `proposal_valid`, `checks_passed`, `max_diff_files`, `max_diff_lines`, `max_total_tokens`, `max_model_calls`, `forbid_net_test_deletion`, `forbidden_paths`).

## Running Benchmarks

### Validate a suite
```sh
uv run python -m factory.benchmarks validate --suite benchmarks/synthetic
```

### Offline CI replay (`--fake-model`)
```sh
uv run python -m factory.benchmarks run \
  --suite benchmarks/synthetic \
  --fake-model \
  --out /tmp/bench-out
```

### Live replay (free-tier-first)
Keep `budget_cap_usd: 0.0` in `suite.yaml` unless you explicitly allow capped paid overflow:
```sh
GEMINI_FREE_API_KEY=... uv run python -m factory.benchmarks run \
  --suite examples/<target-slug>/benchmarks \
  --repo /path/to/local/target-clone \
  --config baseline --config candidate \
  --out /tmp/bench-live
```

### Baseline regression checks
Pass a previous `report.json` via `--baseline` to flag pass→fail task regressions, scorer pass→fail regressions, and `>20%` `total_tokens` increases:
```sh
uv run python -m factory.benchmarks run \
  --suite benchmarks/synthetic \
  --fake-model \
  --baseline /tmp/bench-baseline/report.json \
  --out /tmp/bench-candidate
```

## Curating Historical Target Suites

Target-specific task fixtures must live **outside** `factory/`, `agents/`, `scorers/`, and `benchmarks/synthetic/` (enforced by `tests/test_no_target_leaks.py`). Store target suites under `examples/<target-slug>/benchmarks/` (for example, `examples/fantasy-football/benchmarks/`).

To pin 5–10 representative historical issues:

1. **Pick diverse tasks:** include a clean code feature, a bug fix, a refactor with tests (to catch silent test deletion), a `revise` turn, and a previously stalled issue (to catch `no_edits_stall`).
2. **Pin exact pre-fix SHAs:** find the parent commit before the fix landed (`git rev-parse <merge-sha>^1`) and record the full 40-char lowercase hex SHA in `starting_ref`.
3. **Freeze inputs:** save sanitized `issue.json`, normalized `factory.json` (from the target's default branch), `context/`, and optional `plan.md` / `plan_files.json` / `pr.json` under `inputs/<slug>/`. Never commit tokens or private data.
4. **Set tight `expected` assertions:** always enable `forbid_net_test_deletion: true`, `proposal_valid: true`, `checks_passed: true`, and `forbidden_paths: ["factory.yml", ".github/**"]`, plus realistic `max_diff_files`, `max_diff_lines`, `max_total_tokens`, and `max_model_calls` ceilings.
5. **Attach scorers:** list `["test-quality", "plan-adherence", "run-efficiency"]` in `suite.yaml#scorers` so `factory.scorers.runner.grade_run` grades every replay with deterministic pre-checks and rubrics.
6. **Keep `budget_cap_usd: 0.0`:** live replays walk `GEMINI_FREE_API_KEY` first and stop cleanly if the cap is hit.
7. **Validate before running:** run `uv run python -m factory.benchmarks validate --suite examples/<target-slug>/benchmarks`.

## Isolation Guarantees

- Each task runs in a detached temporary git worktree (or detached clone of `repo.bundle`) checked out strictly to `starting_ref`, always cleaned up in `finally`.
- Replay subprocesses strip `GITHUB_*`, `GH_*`, `CLOUDFLARE_*`, `FACTORY_TOKEN`, `SMOKE_AUTH_TOKEN`, `HONEYCOMB_*`, `OTEL_*`, and `TAVILY_API_KEY` (and `GEMINI_*` under `--fake-model`).
- Synthetic `run.json` sets `trigger: "benchmark"` and `dry_run: true`.
- Diff line/file counts reuse `factory.policy.merge.diff_stats` (excluding deleted files and lockfiles from line limits) and test-deletion checks reuse `factory.scorers.checks.check_no_net_test_deletion`.
